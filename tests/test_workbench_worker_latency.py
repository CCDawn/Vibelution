"""Workbench worker handoff, ownership and process GC policy."""

import asyncio
import gc
import sys
import threading
import time

import pytest

from core.web.startup_jobs import StartupJobGroup
from scripts.web_workbench import workbench_gc_budget


def test_worker_delivery_does_not_poll_until_completion(monkeypatch):
    async def exercise():
        jobs = StartupJobGroup()
        sleep = asyncio.sleep
        delays = []

        async def observe(delay):
            delays.append(delay)
            await sleep(delay)

        monkeypatch.setattr(asyncio, "sleep", observe)

        def callback():
            time.sleep(0.035)
            return threading.current_thread()

        worker = await jobs.run_sync("handoff", callback)
        assert not worker.is_alive()
        assert not any(delay >= 0.02 for delay in delays)
        assert (await jobs.shutdown(deadline=time.monotonic() + 1))["closed"]

    asyncio.run(exercise())


def test_cancelled_owner_retires_late_worker_without_losing_failure():
    async def exercise():
        jobs = StartupJobGroup()
        started, release = threading.Event(), threading.Event()

        def fail_late():
            started.set()
            release.wait(2)
            raise ValueError("late")

        task = jobs.start_thread("late", fail_late)
        try:
            assert await asyncio.to_thread(started.wait, 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert jobs._workers
        finally:
            release.set()
        async with asyncio.timeout(2):
            while jobs._workers:
                await asyncio.sleep(0.005)
        assert (await jobs.shutdown(deadline=time.monotonic() + 1))["failedOwnerCount"] == 1

    asyncio.run(exercise())


def test_gc_budget_is_scoped_and_respects_overrides():
    original = gc.get_threshold()
    enabled = gc.isenabled()
    try:
        gc.enable()
        gc.set_threshold(700, 10, 10)
        with pytest.raises(ValueError), workbench_gc_budget():
            supported = sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 12)
            assert gc.get_threshold() == ((4096 if supported else 700), 10, 10)
            raise ValueError("server stopped")
        assert gc.get_threshold() == (700, 10, 10)
        with workbench_gc_budget():
            gc.set_threshold(9000, 13, 15)
        with workbench_gc_budget():
            assert gc.get_threshold() == (9000, 13, 15)
        gc.set_threshold(700, 10, 10)
        gc.disable()
        with workbench_gc_budget():
            assert not gc.isenabled()
            assert gc.get_threshold() == (700, 10, 10)
    finally:
        gc.set_threshold(*original)
        if enabled:
            gc.enable()
