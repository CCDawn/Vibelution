"""Offline stdlib regressions for the Dawn GPU job executor."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from scripts import research_dawn_gpu_exec as runner


def _canonical(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


OK_SCRIPT = '''\
import argparse, json, os, sys
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument("--input", required=True)
parser.add_argument("--output-dir", required=True)
parser.add_argument("--checkpoint", required=True)
parser.add_argument("--max-seconds", required=True)
args = parser.parse_args()
out = Path(args.output_dir)
payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
observed = {
    "input": payload,
    "checkpoint": args.checkpoint,
    "maxSeconds": float(args.max_seconds),
    "cwd": os.getcwd(),
    "env": {key: key in os.environ for key in (
        "PATH", "HF_TOKEN", "OPENAI_API_KEY", "AWS_SECRET_ACCESS_KEY"
    )},
}
(out / "child-observed.json").write_text(json.dumps(observed), encoding="utf-8")
(out / "metrics.json").write_text('{"loss": 0.125, "step": 4}', encoding="utf-8")
(out / "checkpoint.pt").write_bytes(b"trained-checkpoint")
print("dawn stdout")
print("dawn stderr", file=sys.stderr)
'''

FAIL_SCRIPT = '''\
import sys
print("child failure detail", file=sys.stderr)
raise SystemExit(7)
'''

BAD_METRICS_SCRIPT = '''\
import argparse
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument("--input")
parser.add_argument("--output-dir", required=True)
parser.add_argument("--checkpoint")
parser.add_argument("--max-seconds")
args = parser.parse_args()
out = Path(args.output_dir)
(out / "metrics.json").write_text('{"bad key": 1}', encoding="utf-8")
(out / "checkpoint.pt").write_bytes(b"ok")
'''

BAD_VALUE_SCRIPT = '''\
import argparse
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument("--input")
parser.add_argument("--output-dir", required=True)
parser.add_argument("--checkpoint")
parser.add_argument("--max-seconds")
args = parser.parse_args()
out = Path(args.output_dir)
(out / "metrics.json").write_text('{"loss": NaN}', encoding="utf-8")
(out / "checkpoint.pt").write_bytes(b"ok")
'''

MISSING_CHECKPOINT_SCRIPT = '''\
import argparse
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument("--input")
parser.add_argument("--output-dir", required=True)
parser.add_argument("--checkpoint")
parser.add_argument("--max-seconds")
args = parser.parse_args()
(Path(args.output_dir) / "metrics.json").write_text('{"loss": 1.0}', encoding="utf-8")
'''


def sleep_script(marker: Path) -> str:
    spawned = marker.with_suffix(".spawned")
    return f'''\
import subprocess, sys, time
from pathlib import Path
code = "import time; from pathlib import Path; time.sleep(1.1); Path({str(marker)!r}).write_text('late')"
child = subprocess.Popen([sys.executable, "-c", code])
Path({str(spawned)!r}).write_text(str(child.pid), encoding="utf-8")
time.sleep(30)
'''


class Case:
    def __init__(self, root: Path, *, script: str | None = None):
        self.root = root
        self.experiment = root / "experiment"
        (self.experiment / "checkpoints").mkdir(parents=True)
        self.checkpoint = self.experiment / "checkpoints" / "base.pt"
        self.checkpoint.write_bytes(b"base-checkpoint-bytes")
        self.entrypoint = self.experiment / "run_dawn.py"
        self.entrypoint.write_text(script or OK_SCRIPT, encoding="utf-8")
        self.output = root / "fresh-output"
        self.job_path = root / "job.json"
        self.quote_digest = "b" * 64
        image = "registry.example/dawn:verified-1"
        self.spec = {
            "teamId": "team-1",
            "experimentId": "exp-1",
            "experimentRevision": 2,
            "experimentStatus": "approved",
            "experimentSpecDigest": None,
            "approvalEvidence": {"approvedBy": "operator"},
            "codeCommit": "a" * 40,
            "entrypoint": "dawn-p13",
            "environmentFingerprint": {"image": image},
            "config": {"provider": "autodl", "scheduler": "msa2"},
            "dataVersion": "dataset-样本-v3",
            "baseCheckpointHash": _sha(self.checkpoint.read_bytes()),
            "seed": 17,
            "resourceBudget": {
                "gpu_model": "RTX 4090",
                "gpu_count": 1,
                "region": "west-b",
                "image": image,
                "base_image_uuid": "",
                "duration_hours": 2,
                "max_hourly_cents": 500,
            },
            "expectedOutputs": [
                {
                    "kind": "dawn-gpu-report",
                    "mediaType": "application/json",
                    "required": True,
                }
            ],
            "failureCriteria": {"missingReport": True, "invalidDigest": True},
        }
        self.job = {
            "jobId": "job-001",
            "teamId": "team-1",
            "experimentId": "exp-1",
            "experimentRevision": 2,
            "status": "running",
            "leaseId": "lease_001",
            "fencingEpoch": 1,
            "workerId": "msa2-autodl-" + self.quote_digest,
            "specHash": _sha(_canonical(self.spec).encode("utf-8")),
            "spec": self.spec,
        }
        self.manifest = {
            "schema": runner.DEPLOYMENT_SCHEMA,
            "jobId": "job-001",
            "teamId": "team-1",
            "specHash": self.job["specHash"],
            "quoteDigest": self.quote_digest,
            "codeCommit": "a" * 40,
            "seed": 17,
            "dataVersion": "dataset-样本-v3",
            "baseCheckpointHash": self.spec["baseCheckpointHash"],
            "checkpointPath": "checkpoints/base.pt",
            "entrypointSha256": _sha(self.entrypoint.read_bytes()),
            "image": image,
            "gpuModel": "RTX 4090",
            "gpuCount": 1,
        }
        self.write_job()
        self.write_manifest()

    def write_job(self):
        self.job_path.write_text(json.dumps(self.job, ensure_ascii=False), encoding="utf-8")

    def write_manifest(self, value=None):
        target = self.experiment / runner.MANIFEST_NAME
        target.write_text(json.dumps(value or self.manifest, ensure_ascii=False), encoding="utf-8")

    def replace_script(self, text: str):
        self.entrypoint.write_text(text, encoding="utf-8")
        self.manifest["entrypointSha256"] = _sha(self.entrypoint.read_bytes())
        self.write_manifest()


class DawnGpuExecutorTests(unittest.TestCase):
    def _assert_rejected(self, case: Case, message: str | None = None):
        probed = []

        def probe(model, count):
            probed.append((model, count))

        with self.assertRaises(runner.DawnGpuExecError) as caught:
            runner.execute_job(
                case.job_path, case.experiment, case.output, 10, gpu_probe=probe
            )
        if message:
            self.assertIn(message, str(caught.exception))
        self.assertEqual(probed, [])
        self.assertFalse(case.output.exists())

    def test_success_returns_report_fragment_and_persists_controlled_files(self):
        with tempfile.TemporaryDirectory() as raw:
            case = Case(Path(raw))
            probe_calls = []
            secret_env = {
                "HF_TOKEN": "do-not-leak",
                "OPENAI_API_KEY": "do-not-leak",
                "AWS_SECRET_ACCESS_KEY": "do-not-leak",
            }
            with mock.patch.dict(os.environ, secret_env):
                report = runner.execute_job(
                    case.job_path,
                    case.experiment,
                    case.output,
                    10,
                    gpu_probe=lambda model, count: probe_calls.append((model, count)),
                )
            self.assertEqual(probe_calls, [("RTX 4090", 1)])
            self.assertEqual(
                set(report),
                {"specHash", "quoteDigest", "checkpointHash", "logHash", "metrics"},
            )
            self.assertEqual(report["specHash"], case.job["specHash"])
            self.assertEqual(report["quoteDigest"], case.quote_digest)
            self.assertEqual(report["metrics"], {"loss": 0.125, "step": 4})
            self.assertEqual(
                report["checkpointHash"],
                _sha((case.output / "result" / "checkpoint.pt").read_bytes()),
            )
            self.assertEqual(
                report["logHash"], _sha((case.output / runner.LOG_NAME).read_bytes())
            )
            self.assertNotIn("shutdownReceiptHash", report)
            self.assertNotIn("costCents", report)
            self.assertEqual(
                json.loads((case.output / runner.REPORT_NAME).read_text(encoding="utf-8")),
                report,
            )
            saved = json.loads((case.output / "input.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["schema"], runner.INPUT_SCHEMA)
            self.assertEqual(saved["specHash"], case.job["specHash"])
            self.assertNotIn("do-not-leak", json.dumps(saved))
            observed = json.loads(
                (case.output / "result" / "child-observed.json").read_text(encoding="utf-8")
            )
            self.assertTrue(observed["env"]["PATH"])
            for key in ("HF_TOKEN", "OPENAI_API_KEY", "AWS_SECRET_ACCESS_KEY"):
                self.assertFalse(observed["env"][key])
            self.assertEqual(observed["cwd"], str((case.output / "result").resolve()))
            self.assertEqual(Path(observed["checkpoint"]), case.checkpoint.resolve())
            self.assertGreater(observed["maxSeconds"], 0)
            self.assertLessEqual(observed["maxSeconds"], 10)
            log = (case.output / runner.LOG_NAME).read_text(encoding="utf-8")
            self.assertIn("dawn stdout", log)
            self.assertIn("dawn stderr", log)

    def test_cli_prints_the_same_report_fragment(self):
        with tempfile.TemporaryDirectory() as raw:
            case = Case(Path(raw))
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = runner.main(
                    [
                        "--job-json", str(case.job_path),
                        "--experiment-dir", str(case.experiment),
                        "--output-root", str(case.output),
                        "--max-seconds", "10",
                    ],
                    gpu_probe=lambda model, count: None,
                )
            self.assertEqual(code, 0, stderr.getvalue())
            self.assertEqual(
                json.loads(stdout.getvalue()),
                json.loads((case.output / runner.REPORT_NAME).read_text(encoding="utf-8")),
            )

    def test_nonzero_bad_metrics_and_missing_checkpoint_are_rejected(self):
        modes = [
            (FAIL_SCRIPT, "exited with code 7"),
            (BAD_METRICS_SCRIPT, "invalid key"),
            (BAD_VALUE_SCRIPT, "non-finite JSON"),
            (MISSING_CHECKPOINT_SCRIPT, "checkpoint"),
        ]
        for script, expected in modes:
            with self.subTest(script=script[:18]), tempfile.TemporaryDirectory() as raw:
                case = Case(Path(raw), script=script)
                with self.assertRaises(runner.DawnGpuExecError) as caught:
                    runner.execute_job(
                        case.job_path,
                        case.experiment,
                        case.output,
                        10,
                        gpu_probe=lambda model, count: None,
                    )
                self.assertIn(expected, str(caught.exception))
                self.assertTrue((case.output / runner.LOG_NAME).is_file())
                self.assertFalse((case.output / runner.REPORT_NAME).exists())

    def test_replay_is_refused_before_probe_or_child_execution(self):
        with tempfile.TemporaryDirectory() as raw:
            case = Case(Path(raw))
            first = runner.execute_job(
                case.job_path,
                case.experiment,
                case.output,
                10,
                gpu_probe=lambda model, count: None,
            )
            before = (case.output / runner.REPORT_NAME).read_bytes()
            called = []
            with self.assertRaises(runner.DawnGpuExecError) as caught:
                runner.execute_job(
                    case.job_path,
                    case.experiment,
                    case.output,
                    10,
                    gpu_probe=lambda model, count: called.append(1),
                )
            self.assertIn("already exist", str(caught.exception))
            self.assertEqual(called, [])
            self.assertEqual((case.output / runner.REPORT_NAME).read_bytes(), before)
            self.assertEqual(
                json.loads((case.output / runner.REPORT_NAME).read_text(encoding="utf-8")), first
            )

    def test_manifest_binding_and_deployed_asset_tampering_is_rejected(self):
        mutations = {
            "jobId": "job-other",
            "teamId": "team-other",
            "specHash": "0" * 64,
            "quoteDigest": "c" * 64,
            "codeCommit": "c" * 40,
            "seed": 18,
            "dataVersion": "dataset-other",
            "baseCheckpointHash": "0" * 64,
            "image": "registry.example/other:latest",
            "gpuModel": "A100",
            "gpuCount": 2,
            "entrypointSha256": "0" * 64,
        }
        for field, value in mutations.items():
            with self.subTest(field=field), tempfile.TemporaryDirectory() as raw:
                case = Case(Path(raw))
                tampered = dict(case.manifest)
                tampered[field] = value
                case.write_manifest(tampered)
                expected = "run_dawn.py" if field == "entrypointSha256" else field
                self._assert_rejected(case, expected)
        with tempfile.TemporaryDirectory() as raw:
            case = Case(Path(raw))
            case.checkpoint.write_bytes(b"modified-base-checkpoint")
            self._assert_rejected(case, "base checkpoint hash")
        with tempfile.TemporaryDirectory() as raw:
            case = Case(Path(raw))
            case.entrypoint.write_text(OK_SCRIPT + "\n# changed\n", encoding="utf-8")
            self._assert_rejected(case, "run_dawn.py")
        with tempfile.TemporaryDirectory() as raw:
            case = Case(Path(raw))
            manifest = dict(case.manifest)
            manifest["checkpointPath"] = "../escape.pt"
            case.write_manifest(manifest)
            self._assert_rejected(case, "checkpointPath")

    def test_job_tampering_unknown_entrypoint_and_bad_worker_are_rejected(self):
        with tempfile.TemporaryDirectory() as raw:
            case = Case(Path(raw))
            case.job["spec"]["seed"] = 999
            case.write_job()
            self._assert_rejected(case, "specHash")
        with tempfile.TemporaryDirectory() as raw:
            case = Case(Path(raw))
            case.job["workerId"] = "attacker-command"
            case.write_job()
            self._assert_rejected(case, "workerId")
        with tempfile.TemporaryDirectory() as raw:
            case = Case(Path(raw))
            case.job["spec"]["entrypoint"] = "python -c malicious"
            case.job["specHash"] = _sha(_canonical(case.job["spec"]).encode("utf-8"))
            case.manifest["specHash"] = case.job["specHash"]
            case.write_job()
            case.write_manifest()
            self._assert_rejected(case, "entrypoint")
        with tempfile.TemporaryDirectory() as raw:
            case = Case(Path(raw))
            case.job_path.write_text('{"status":', encoding="utf-8")
            self._assert_rejected(case, "invalid or unreadable")
        with tempfile.TemporaryDirectory() as raw:
            case = Case(Path(raw))
            case.job_path.write_text('{"status": NaN}', encoding="utf-8")
            self._assert_rejected(case, "non-finite JSON")
        with tempfile.TemporaryDirectory() as raw:
            case = Case(Path(raw))
            case.job_path.write_text('{"status":"running","status":"running"}', encoding="utf-8")
            self._assert_rejected(case, "duplicate JSON key")

    def test_gpu_probe_uses_argv_and_rejects_wrong_count_or_model(self):
        def fake_run(command, **options):
            self.assertIsInstance(command, list)
            self.assertEqual(command[0], "nvidia-smi")
            self.assertNotEqual(options.get("shell"), True)
            self.assertEqual(options["env"].get("HF_TOKEN"), None)
            return SimpleNamespace(returncode=0, stdout=fake_run.stdout)

        with mock.patch.object(runner.subprocess, "run", side_effect=fake_run):
            fake_run.stdout = "NVIDIA GeForce RTX 4090\n"
            runner._probe_gpu("RTX 4090", 1)
            fake_run.stdout = "RTX 4090\nRTX 4090\n"
            with self.assertRaises(runner.DawnGpuExecError):
                runner._probe_gpu("RTX 4090", 1)
            fake_run.stdout = "NVIDIA A100\n"
            with self.assertRaises(runner.DawnGpuExecError):
                runner._probe_gpu("RTX 4090", 1)
        with mock.patch.object(
            runner.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(["nvidia-smi"], 10),
        ), self.assertRaises(runner.DawnGpuExecTimeout):
            runner._probe_gpu("RTX 4090", 1)
        with tempfile.TemporaryDirectory() as raw:
            case = Case(Path(raw))

            def bad_probe(model, count):
                raise runner.DawnGpuExecError("GPU model does not match")

            with self.assertRaises(runner.DawnGpuExecError):
                runner.execute_job(
                    case.job_path, case.experiment, case.output, 10, gpu_probe=bad_probe
                )
            self.assertFalse(case.output.exists())

    def test_paths_are_bounded_and_existing_output_is_rejected(self):
        with tempfile.TemporaryDirectory() as raw:
            case = Case(Path(raw))
            inside = case.experiment / "nested-output"
            with self.assertRaises(runner.DawnGpuExecError):
                runner.execute_job(
                    case.job_path,
                    case.experiment,
                    inside,
                    10,
                    gpu_probe=lambda model, count: None,
                )
            self.assertFalse(inside.exists())
            with self.assertRaises(runner.DawnGpuExecError):
                runner.execute_job(
                    case.job_path,
                    case.experiment,
                    case.root / "missing-parent" / "out",
                    10,
                    gpu_probe=lambda model, count: None,
                )
            with self.assertRaises(runner.DawnGpuExecError):
                runner.execute_job(
                    case.job_path,
                    case.experiment,
                    case.output,
                    10,
                    stop_file=case.root / "missing-stop" / "stop",
                    gpu_probe=lambda model, count: None,
                )
            case.output.mkdir()
            with self.assertRaises(runner.DawnGpuExecError) as caught:
                runner.execute_job(
                    case.job_path,
                    case.experiment,
                    case.output,
                    10,
                    gpu_probe=lambda model, count: None,
                )
            self.assertIn("already exist", str(caught.exception))
        with tempfile.TemporaryDirectory() as raw:
            case = Case(Path(raw))
            for unsafe in (Path.cwd().anchor, Path.home()):
                with self.subTest(unsafe=unsafe), self.assertRaises(runner.DawnGpuExecError):
                    runner.execute_job(
                        case.job_path,
                        unsafe,
                        case.output,
                        10,
                        gpu_probe=lambda model, count: None,
                    )

    def test_effective_limit_never_exceeds_reservation_or_operator_cap(self):
        self.assertEqual(runner._limit_seconds(9999, 1), 3600.0)
        self.assertEqual(runner._limit_seconds(12.5, 2), 12.5)
        for bad in (0, -1, True, float("nan"), float("inf")):
            with self.assertRaises(runner.DawnGpuExecError):
                runner._limit_seconds(bad, 1)

    def test_timeout_kills_process_group_and_refuses_report(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            marker = root / "late.marker"
            spawned = marker.with_suffix(".spawned")
            case = Case(root, script=sleep_script(marker))
            started = time.monotonic()
            with self.assertRaises(runner.DawnGpuExecTimeout):
                runner.execute_job(
                    case.job_path,
                    case.experiment,
                    case.output,
                    0.9,
                    gpu_probe=lambda model, count: None,
                )
            self.assertLess(time.monotonic() - started, 4)
            self.assertTrue(spawned.is_file())
            time.sleep(1.2)
            self.assertFalse(marker.exists())
            self.assertFalse((case.output / runner.REPORT_NAME).exists())
            self.assertTrue((case.output / runner.LOG_NAME).is_file())

    def test_external_stop_file_terminates_running_process_group(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            marker = root / "stopped.marker"
            spawned = marker.with_suffix(".spawned")
            case = Case(root, script=sleep_script(marker))
            stop_file = root / "stop.request"

            def trigger_stop():
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and not spawned.exists():
                    time.sleep(0.02)
                stop_file.write_text("stop", encoding="utf-8")

            watcher = threading.Thread(target=trigger_stop, daemon=True)
            watcher.start()
            try:
                with self.assertRaises(runner.DawnGpuExecStopped):
                    runner.execute_job(
                        case.job_path,
                        case.experiment,
                        case.output,
                        10,
                        stop_file=stop_file,
                        gpu_probe=lambda model, count: None,
                    )
            finally:
                watcher.join(timeout=5)
            self.assertFalse(watcher.is_alive())
            self.assertTrue(spawned.is_file())
            time.sleep(1.2)
            self.assertFalse(marker.exists())
            self.assertFalse((case.output / runner.REPORT_NAME).exists())


if __name__ == "__main__":
    unittest.main()
