"""Explicit Linux integration check. Uses private fixtures and transient user units only."""

import os
import time

import pytest

from core.research.kaggle import cpu
from tests.test_kaggle_jobs import CODE, isolated_queue, propose  # noqa: F401

pytestmark = pytest.mark.skipif(
    os.getenv("VIBELUTION_KAGGLE_CPU_TEST") != "1",
    reason="requires opt-in for real systemd user units and bubblewrap",
)


def wait(q, job):
    for _ in range(100):
        job = q.poll(job["jobId"])
        if job["status"] != "running":
            return job
        time.sleep(0.1)
    pytest.fail("solver did not reach a terminal state")


def test_isolated_processes_and_resource_limits(queue, monkeypatch):
    q = queue
    active = []
    canary = q.root / "synthetic-private-file"
    canary.write_text("host-only")
    monkeypatch.setenv("SYNTHETIC_PRIVATE_VALUE", "host-only")
    code = (
        b"""
import os, json, time, socket
from pathlib import Path
assert set(os.listdir('/')) == {'usr','lib','lib64','solver.py','layout.csv','parameters.json','tmp','submission.csv'}
assert not (set(os.environ)-{'PWD','LC_CTYPE'})
assert {name for _,name in socket.if_nameindex()} == {'lo'}
assert not Path(HOST_CANARY).exists()
for path in ('/','/solver.py','/layout.csv','/parameters.json'):
    assert os.statvfs(path).f_flag & os.ST_RDONLY
seed = str(json.load(open('/parameters.json'))['seed'])
assert not Path('/tmp/test').exists()
Path('/tmp/test').write_text(seed)
time.sleep(2)
assert Path('/tmp/test').read_text()==seed
""".replace(b"HOST_CANARY", ascii(str(canary)).encode())
        + CODE
    )

    def start(key, source, seed=0, **opts):
        plan = q.plan(source, seed=seed, limits=cpu.Limits(**opts))
        job = q.dispatch(propose(q, plan, key), source)
        active.append(job)
        return job

    try:
        pair = [start(str(i), code, i) for i in (1, 2)]
        assert all(q.poll(j["jobId"])["status"] == "running" for j in pair)
        assert start("over-capacity", CODE)["failureCode"] == "resource_exhausted"
        for job in pair:
            assert wait(q, job)["status"] == "succeeded"
        assert canary.read_text() == "host-only"
        sleep = b"import time; time.sleep(30)"
        timed = start("time", sleep, seconds=1)
        assert wait(q, timed)["failureCode"] == "timeout"
        memory = start("memory", b"bytearray(96*1024*1024)", memoryMiB=64)
        assert wait(q, memory)["failureCode"] == "resource_exhausted"
        cancelled = start("cancel", sleep)
        assert q.cancel(cancelled["jobId"])["status"] == "cancelled"
        assert wait(q, start("malformed", b"pass"))["failureCode"] == "invalid_output"
    finally:
        for job in active:
            if q._job(job["jobId"])["status"] == "running":
                q.cancel(job["jobId"])
            assert cpu.inspect_unit(q._paths(job)[1]).status == "missing"
