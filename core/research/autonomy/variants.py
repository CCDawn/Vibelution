"""Small, run-local experiments. Only full checks can enter selection."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context


def diagnose(stages):
    """First unobserved stage, or None. Missing evidence must stay unknown."""
    for name, count in stages.items():
        if count is None:
            return "unknown"
        if type(count) is not int or count < 0:
            raise ValueError("invalid stage count")
        if not count:
            return name
    return None


def batch(controls, alternatives, *, screen, evaluate, stopped):
    """One child per admitted control, one change per child. No nested pools.

    Callers scope controls to the same parent and data. A screen returns
    (advance, evidence). Its output can never become a measured result.
    """
    jobs = {(key, ""): plan for key, plan in controls.items()}
    for key, plan in controls.items():
        for axis, value in alternatives(plan):
            if axis not in plan:
                raise ValueError("unknown axis")
            child = {**plan, axis: value}
            if child not in jobs.values():
                jobs[key, axis] = child
                break

    def run(axis, config):
        if stopped():
            raise InterruptedError
        advance, evidence = screen(config) if axis else (True, None)
        if stopped():
            raise InterruptedError
        return config, evidence, evaluate(config) if advance else None

    results = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {
            pool.submit(copy_context().run, run, key[1], config): key
            for key, config in jobs.items()
        }
        try:
            for future in as_completed(futures):
                results[futures[future]] = future.result()
        finally:
            for future in futures:
                future.cancel()
    return {key: results[key] for key in jobs}
