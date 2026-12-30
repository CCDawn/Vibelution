"""Local assistant admission, no real model calls or service writes."""

import sqlite3
import subprocess
from contextlib import closing

import pytest

from scripts.assistant_ops import continuation as chain
from scripts.assistant_ops import notice
from scripts.assistant_ops.ledger import Ledger


class Workbench:
    def __init__(self):
        self.posts = []
        self.team = {
            "team": {"status": "active"},
            "members": [{"model": "ds", "status": "active"} for _ in range(5)],
        }
        self.view = {
            "runId": "a" * 32,
            "status": "completed",
            "source": "dataset",
            "blindRows": 13,
            "formalBest": 123566,
            "best": 123587,
            "submissionEligible": False,
            "nextDatasetPolicy": {"lead": "A · xhigh", "solver": "cpp", "blindRows": 0},
            "datasetPolicyInvalid": False,
        }
        self.data = {
            "status": "verified",
            "submissionEligible": False,
            "dataset": {
                "rows": 1000,
                "archiveSha256": "b" * 64,
                "snapshotId": "c" * 64,
            },
        }

    def team_config(self, team):
        assert team == "kaggle-research"
        return self.team

    def get(self, path, **scope):
        assert scope == chain.SCOPE
        return self.data if path.endswith("data") else self.view

    def post(self, path, body):
        assert path.endswith("santa-research")
        assert body == dict(
            chain.SCOPE,
            action="start_dataset",
            snapshotId="c" * 64,
            runId=self.view["runId"],
        )
        self.posts.append(body)
        self.view.update(status="running", runId=str(len(self.posts)) * 32, blindRows=0)
        return self.view

    def finish(self, score=123566):
        self.view.update(
            status="completed",
            rows=1000,
            rounds=[{}],
            baseline=self.view["formalBest"],
            best=score,
            formalBest=score,
        )


@pytest.fixture
def armed():
    with closing(sqlite3.connect(":memory:")) as db:
        store = Ledger(db)
        api = Workbench()
        assert chain.tick(store, api) is None
        chain.arm(
            store,
            "kg-" + "1" * 24,
            "a" * 32,
            3,
            {
                "snapshot": "c" * 64,
                "archive": "b" * 64,
                "lead": "A · xhigh",
                "model": "ds",
                "goalBelow": 123000,
                "best": 123566,
            },
        )
        yield store, api


def test_chain_rechecks_each_receipt_and_caps_total(armed):
    store, api = armed
    for i in range(3):
        assert chain.tick(store, api)["left"] == 2 - i
        assert chain.tick(store, api)["state"] == "running"
        assert len(api.posts) == i + 1
        api.finish(123560 - i)
    assert chain.tick(store, api)["state"] == "budget"
    assert len(api.posts) == 3


@pytest.mark.parametrize(
    "cause",
    [
        "stopped",
        "stopping",
        "failed",
        "replaced",
        "blind",
        "model",
        "config",
        "archive",
        "incomplete",
        "score",
    ],
)
def test_no_restart_after_stop_or_drift(armed, cause):
    store, api = armed
    chain.tick(store, api)
    api.finish()
    if cause == "model":
        api.team["members"][0]["model"] = "other"
    elif cause == "config":
        api.view["nextDatasetPolicy"]["solver"] = "builtin"
    elif cause == "archive":
        api.data["dataset"]["archiveSha256"] = "d" * 64
    elif cause == "replaced":
        api.view["runId"] = "e" * 32
    elif cause == "blind":
        api.view["blindRows"] = 13
    elif cause == "incomplete":
        api.view["rounds"] = []
    elif cause == "score":
        api.view["best"] = 123565
    else:
        api.view["status"] = cause
    assert chain.tick(store, api)["state"] not in chain.ACTIVE
    chain.tick(store, api)
    assert len(api.posts) == 1


def test_no_retry_after_ambiguous_admission(armed):
    store, api = armed

    def lost(*args):
        api.posts.append(args)
        raise TimeoutError

    api.post = lost
    with pytest.raises(TimeoutError):
        chain.tick(store, api)
    assert chain.tick(store, api)["state"] == "uncertain"
    assert len(api.posts) == 1


def test_stall(armed):
    store, api = armed
    chain.tick(store, api)
    api.finish()
    chain.tick(store, api)
    api.finish()
    assert chain.tick(store, api)["state"] == "plateau"
    assert len(api.posts) == 2


@pytest.mark.parametrize("mode", ["expire", "cancel", "goal"])
def test_budget_and_operator(armed, mode, monkeypatch):
    store, api = armed
    plan = chain.tick(store, api)
    api.finish(122999)
    if mode == "expire":
        monkeypatch.setattr(chain, "now", lambda: plan["expires"])
    elif mode == "cancel":
        chain.cancel(store, plan["run"])
    assert (
        chain.tick(store, api)["state"]
        == {"expire": "expired", "cancel": "cancelled", "goal": "goal"}[mode]
    )
    assert len(api.posts) == 1


def test_uncertain_notice_stays_visible_without_requeue(armed):
    store, _ = armed
    thread = "00000000-1111-2222-3333-444444444444"
    store.mark("task/1", "waiting")

    def lost(*args):
        raise subprocess.TimeoutExpired("queue", 1)

    with pytest.raises(subprocess.TimeoutExpired):
        notice.enqueue(store, thread, lost)
    assert notice.enqueue(store, thread, lost) == 0
    (event,) = notice.outstanding(store)
    assert event["deliveryUncertain"] and not event.get("queued")
    store.mark("task/2", "pending")
    assert notice.enqueue(store, thread, lambda *args: None) == 1
    store.mark("task/1", "")
    assert not notice.outstanding(store)


def test_unavailable_thread_defers_only_before_send(armed, monkeypatch):
    store, _ = armed
    thread = "00000000-1111-2222-3333-444444444444"
    store.mark("task/1", "waiting")
    sent = []

    def busy(_):
        raise notice.QueueUnavailable()

    monkeypatch.setattr(notice, "_probe", busy)
    monkeypatch.setattr(notice.subprocess, "run", lambda *a, **k: sent.append(a))
    assert notice.enqueue(store, thread, notice.queue_local) == 0
    (event,) = notice.outstanding(store)
    assert event["deliveryDeferred"] and not event.get("deliveryUncertain") and not sent
    monkeypatch.setattr(notice, "_probe", lambda t: None)
    assert notice.enqueue(store, thread, notice.queue_local) == 1
    assert len(sent) == 1 and not notice.outstanding(store)


def test_explicit_rearm_only_preserves_existing_scope_and_remaining_budget(armed):
    store, api = armed
    plan = chain.tick(store, api)
    chain.cancel(store, plan["run"])
    settings = {
        k: plan[k]
        for k in ("snapshot", "archive", "lead", "model", "goalBelow", "best")
    }
    for budget, contract in [(3, settings), (2, dict(settings, model="changed"))]:
        with pytest.raises(ValueError, match="already_used"):
            chain.arm(store, plan["campaign"], plan["run"], budget, contract)
    resumed = chain.arm(store, plan["campaign"], plan["run"], 2, settings)
    assert resumed["expires"] == plan["expires"]
    assert chain.tick(store, api)["left"] == 2
    assert len(api.posts) == 1
    api.finish()
    assert chain.tick(store, api)["left"] == 1
    assert len(api.posts) == 2
