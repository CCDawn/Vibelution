"""Explicit, bounded continuation via the existing team command and ledger.

Only the local operator arms a chain. Neither patrol observations nor model
responses confer permission to dispatch. The CLI holds the ledger writer lock.
"""

import re

from .client import check, digest
from .ledger import now

SCOPE = {"teamId": "kaggle-research", "researchProjectId": "kaggle-santa-2026"}
SLOT = "santa"
ACTIVE = {"armed", "running"}


def _save(store, plan, state, **changes):
    row = store.put("continuation", SLOT, dict(plan, state=state, **changes))
    issue = {"uncertain": "uncertain", "changed": "waiting", "failed": "failed"}
    store.mark("continuation/" + SLOT, issue.get(state, ""))
    return row


def cancel(store, run):
    plan = store.get("continuation", SLOT)
    check(plan and plan["run"] == run, "stale_chain")
    check(plan["state"] in ACTIVE, "inactive_chain")
    return _save(store, plan, "cancelled")


def arm(store, campaign, run, batches, settings):
    check(re.fullmatch(r"kg-[a-f0-9]{24}", campaign), "invalid_campaign")
    check(re.fullmatch(r"[a-f0-9]{32}", run), "invalid_run")
    check(1 <= batches <= 3, "invalid_budget")
    check(
        isinstance(settings, dict)
        and set(settings)
        == {"snapshot", "archive", "lead", "model", "goalBelow", "best"},
        "invalid_contract",
    )
    for key in ("snapshot", "archive"):
        check(re.fullmatch("[a-f0-9]{64}", settings[key]), "invalid_digest")
    check(settings["lead"].endswith(" · xhigh") and settings["model"], "invalid_models")
    check(0 < settings["goalBelow"] < settings["best"] <= 4096000, "invalid_goal")
    old = store.get("continuation", SLOT)
    check(not old or old["state"] not in ACTIVE | {"uncertain"}, "chain_exists")
    if old and old["run"] == run:
        # Only a local explicit re-arm can undo a pause. Preserve expiry,
        # experiment identity and remaining quota. tick still reserves once.
        check(
            old["state"] == "cancelled"
            and old["campaign"] == campaign
            and now() < old["expires"]
            and batches <= old["left"]
            and all(old[k] == v for k, v in settings.items()),
            "already_used",
        )
        return _save(store, old, "armed", left=batches)
    return _save(
        store,
        dict(
            settings,
            campaign=campaign,
            run=run,
            left=batches,
            expires=now() + 4 * 3600,
            flat=0,
        ),
        "armed",
    )


def tick(store, api):
    plan = store.get("continuation", SLOT)
    if not plan or plan["state"] not in ACTIVE:
        return plan
    if now() >= plan["expires"]:
        return _save(store, plan, "expired")
    path = f"kaggle/campaigns/{plan['campaign']}/santa-"
    view = api.get(path + "research", **SCOPE)
    if view["runId"] != plan["run"] or view["source"] != "dataset":
        return _save(store, plan, "changed")
    if view["status"] == "running":
        return plan
    if view["status"] in ("stopping", "stopped"):
        return _save(store, plan, "stopped")
    if view["status"] != "completed":
        return _save(store, plan, "failed")

    best = view["formalBest"]
    # Only an explicitly selected starting record may be a blind diagnostic.
    if type(best) is not int or best > plan["best"]:
        return _save(store, plan, "changed")
    if plan["state"] == "running":
        if (
            view["blindRows"]
            or view["rows"] != 1000
            or not view["rounds"]
            or view["best"] != best
            or type(view["baseline"]) is not int
            or view["baseline"] > plan["best"]
        ):
            return _save(store, plan, "changed")
        plan = dict(plan, flat=plan["flat"] + 1 if best == plan["best"] else 0)
    plan = dict(plan, best=best)
    if best < plan["goalBelow"]:
        return _save(store, plan, "goal")
    if not plan["left"] or plan["flat"] >= 2:
        return _save(store, plan, "budget" if not plan["left"] else "plateau")

    data = api.get(path + "data", **SCOPE)
    dataset = data.get("dataset") or {}
    team = api.team_config(SCOPE["teamId"])
    if (
        view["datasetPolicyInvalid"]
        or view["submissionEligible"] is not False
        or view["nextDatasetPolicy"]
        != {"solver": "cpp", "lead": plan["lead"], "blindRows": 0}
        or data["status"] != "verified"
        or data["submissionEligible"] is not False
        or dataset.get("snapshotId") != plan["snapshot"]
        or dataset.get("archiveSha256") != plan["archive"]
        or dataset.get("rows") != 1000
        or team["team"]["status"] != "active"
        or len(team["members"]) != 5
        or any(
            m.get("model") != plan["model"] or m.get("status") != "active"
            for m in team["members"]
        )
    ):
        return _save(store, plan, "changed")

    # Reserve BEFORE POST. A timeout, crash or concurrent web click may leave an
    # unknown outcome. Never submit a replacement automatically in that case.
    payload = dict(
        SCOPE, runId=plan["run"], snapshotId=plan["snapshot"], action="start_dataset"
    )
    slot = digest([plan["campaign"], payload])
    if store.get("dispatch", slot):
        return _save(store, plan, "uncertain")
    store.put("dispatch", slot, {"at": now(), "after": plan["run"]})
    _save(store, plan, "uncertain")
    receipt = api.post(path + "research", payload)
    check(
        receipt["status"] == "running"
        and receipt["source"] == "dataset"
        and receipt["submissionEligible"] is False
        and not receipt["blindRows"]
        and receipt["runId"] != plan["run"]
        and re.fullmatch("[a-f0-9]{32}", receipt["runId"]),
        "invalid_receipt",
    )
    store.put(
        "dispatch", slot, {"at": now(), "after": plan["run"], "run": receipt["runId"]}
    )
    return _save(store, plan, "running", run=receipt["runId"], left=plan["left"] - 1)
