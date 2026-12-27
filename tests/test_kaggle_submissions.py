"""Offline P4 contract. The account SDK must never be contacted in this suite."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from core.research.kaggle import competition, connection, reader, receipts, squares
from core.web.services.team_workflow.kaggle import autonomy, campaigns, submissions
from tests.test_kaggle_autonomy import idea
from tests.test_kaggle_campaigns import DATA, PATH, SLUG, URL, api, responses  # noqa: F401
from tests.test_kaggle_jobs import campaign, server_operator_scope, units  # noqa: F401

KEY = "1" * 32
ACCOUNT = "2" * 64


class Gateway:
    def __init__(self, snapshot):
        self.snapshot = snapshot
        self.writes = []
        self.reply = {"status": "accepted", "ref": 714}
        self.remote = {"status": "pending", "ref": 714}
        self.account = ACCOUNT

    def check(self):
        return self.snapshot, self.account

    def send(self, row, raw):
        assert row["csvSha256"] == squares.evaluate(raw).csvSha256
        self.writes.append(row["intentId"])
        if isinstance(self.reply, BaseException):
            raise self.reply
        return self.reply

    def inspect(self, row):
        return self.remote


@pytest.fixture
def ready(tmp_path, monkeypatch, request):
    request.getfixturevalue("units")
    source = responses()
    source["list"][0]["userHasEntered"] = True
    snap = competition.parse_snapshot(SLUG, source)
    with server_operator_scope("local", roles=("operator",)):
        q = campaign(tmp_path, monkeypatch, snap, DATA + b"1,2,0,0,0,0\n2,2,1,3,0,0\n")
        import tests.test_kaggle_jobs as fixture

        monkeypatch.setattr(fixture, "CHANGED", DATA + b"1,2,0,0,0,0\n2,2,1,1.1,0,0\n")
        run = autonomy.Research(
            q, lambda e: (idea(e, 1), {"input_tokens": 1, "output_tokens": 1})
        )
        run.start(q._view().snapshotId, "go", rounds=1)
        run.drive()
        assert run.status()["best"]["jobId"]
        gw = Gateway(snap)
        monkeypatch.setattr(connection, "configured", lambda: True)
        monkeypatch.setattr(connection, "Gateway", lambda: gw)
        monkeypatch.setattr(submissions, "watch", lambda *args: None)
        yield q, gw, run


def act(q, action, key=KEY):
    s = autonomy.Research(q).status()
    return submissions.command(q, action, s["snapshotId"], key, s["best"]["csvSha256"])


def test_durable_intent_replay_and_scored_feedback(ready):
    q, gateway, run = ready
    assert act(q, "prepare")["status"] == "prepared"
    assert not gateway.writes
    row = act(q, "confirm")
    assert row["ref"] == 714
    assert act(q, "confirm") == row
    assert act(q, "reconcile")["status"] == "pending"
    gateway.remote = {
        "status": "complete",
        "ref": 714,
        "score": f"{row['localScore']:.5f}",
    }
    final = act(q, "reconcile")
    assert final["status"] == "scored"
    assert final["comparison"] == "matches_display"
    assert act(q, "reconcile") == final
    assert gateway.writes == [KEY]
    assert run.status()["best"]["score"] == row["localScore"]
    with pytest.raises(campaigns.CampaignConflict):
        act(q, "prepare", "3" * 32)
    seen = []

    def model(e):
        seen.append(e)
        return idea(e, 2), {"input_tokens": 1, "output_tokens": 1}

    again = autonomy.Research(q, model)
    again.start(q._view().snapshotId, "after-score")
    again.step()
    assert seen[0]["officialFeedback"]["ref"] == 714
    assert seen[0]["officialFeedback"]["publicScore"] == gateway.remote["score"]


@pytest.mark.parametrize("error", [TimeoutError(), KeyboardInterrupt()])
def test_uncertain_write_only_reconciles(ready, error):
    q, gateway, run = ready
    act(q, "prepare")
    gateway.reply = error
    if isinstance(error, KeyboardInterrupt):
        with pytest.raises(KeyboardInterrupt):
            act(q, "confirm")
    else:
        assert act(q, "confirm")["status"] == "unknown"
    gateway.remote = {"status": "unknown"}
    assert act(q, "reconcile")["status"] == "unknown"
    assert act(q, "confirm")["status"] == "unknown"
    gateway.remote = {"status": "complete", "ref": 1234, "score": "0.98765"}
    final = act(q, "reconcile")
    assert final["status"] == "mismatch"
    assert gateway.writes == [KEY]
    assert run.status()["best"]["score"] != 0.98765


def test_concurrent_confirms_one_write(ready):
    q, gateway, _ = ready
    act(q, "prepare")

    def confirm(_):
        with server_operator_scope("local", roles=("operator",)):
            return act(q, "confirm")["status"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert set(pool.map(confirm, range(4))) <= {"pending", "sending"}
    assert gateway.writes == [KEY]


@pytest.mark.parametrize(
    "field,value",
    [
        ("userHasEntered", False),
        ("numAllowedNow", 1),
        ("metricVersion", 21),
        ("deadline", None),
    ],
)
def test_eligibility_checked_again_after_prepare(ready, field, value):
    q, gateway, _ = ready
    act(q, "prepare")
    gateway.snapshot = gateway.snapshot.model_copy(update={field: value})
    with pytest.raises(campaigns.CampaignConflict):
        act(q, "confirm")
    assert not gateway.writes


def test_revoke_actor_binding_and_rejection(ready):
    q, gateway, _ = ready
    act(q, "prepare")
    with (
        server_operator_scope("other", roles=("operator",)),
        pytest.raises(PermissionError),
    ):
        act(q, "confirm")
    assert act(q, "revoke")["status"] == "revoked"
    assert act(q, "confirm")["status"] == "revoked"
    act(q, "prepare", "b" * 32)
    gateway.reply = {"status": "rejected"}
    assert act(q, "confirm", "b" * 32)["status"] == "rejected"
    assert gateway.writes == ["b" * 32]


def test_hidden_score_simulation_has_no_write_path(request, monkeypatch):
    client, scope, _ = request.getfixturevalue("api")
    src = responses()
    url = URL.replace(SLUG, competition.ATTRITION)
    src["list"][0]["ref"] = url
    src["pages"][2]["content"] = (
        "ROC curve\n id,attrition\n 699689,0.4\n 699690,0.2\n 699691,0.5"
    )
    monkeypatch.setattr(
        reader, "fetch_snapshot", lambda slug: competition.parse_snapshot(slug, src)
    )
    monkeypatch.setattr(
        connection, "Gateway", lambda: pytest.fail("no external action")
    )
    view = client.post(PATH, json={**scope, "url": url}).json()
    assert view["snapshot"]["userHasEntered"] is False and not view["localScoring"]
    path = PATH + "/" + view["campaignId"] + "/submissions"
    body = {**scope, "snapshotId": view["snapshotId"]}
    answer = client.post(path + "/simulate", json=body).json()
    assert answer["source"] == "simulation" and answer["metric"] == "ROC AUC"
    assert answer["comparison"] == "hidden_labels" and answer["rows"] == 3
    assert client.get(path, params=scope).json()["records"] == []
    assert client.post(path + "/confirm", json={**body, "score": 1}).status_code == 422
    assert (
        client.post(
            path + "/prepare", json={**body, "intentId": KEY, "csvSha256": "a" * 64}
        ).status_code
        == 409
    )
    monkeypatch.setenv("VIBELUTION_RESEARCH_OPERATOR_ROLES", "viewer")
    assert client.post(path + "/simulate", json=body).status_code == 403


def test_exact_ref_precision_and_no_score_substitution():
    row = {
        "slug": SLUG,
        "ref": 718,
        "status": "pending",
        "localScore": 23.964491016833172,
    }
    for ref, score in [
        (None, "23.96449"),
        (719, "23.96449"),
        (True, "0.2"),
        (718, "NaN"),
        (718, "-1"),
        (718, None),
    ]:
        state = receipts.settle(row, {"ref": ref, "status": "complete", "score": score})
        assert state["status"] == "unknown" and state["ref"] == 718
        assert "publicScore" not in state
    assert receipts.settle(row, {"ref": 718, "status": "error"})["status"] == "failed"
    assert (
        receipts.settle(row, {"ref": 718, "status": "complete", "score": "23.96449"})[
            "status"
        ]
        == "scored"
    )
    assert (
        receipts.settle(row, {"ref": 718, "status": "complete", "score": "23.96448"})[
            "status"
        ]
        == "mismatch"
    )


def test_disabled_by_default_and_bad_actions(ready, monkeypatch):
    q, gw, _ = ready
    monkeypatch.setattr(connection, "configured", lambda: False)
    with pytest.raises(campaigns.CampaignConflict):
        act(q, "prepare")
    with pytest.raises(ValueError):
        act(q, "retry")
    assert act(q, "simulate")["source"] == "simulation"
    assert not submissions.list_records(q)["records"] and not gw.writes


def test_unchanged_user_cannot_transmit_an_expired_or_replaced_grant(
    ready, monkeypatch
):
    q, gw, _ = ready
    p = act(q, "prepare")
    gw.account = "a" * 64
    with pytest.raises(campaigns.CampaignConflict):
        act(q, "confirm")
    gw.account = ACCOUNT
    with pytest.raises(campaigns.CampaignConflict):
        submissions.command(q, "confirm", p["snapshotId"], KEY, "b" * 64)
    monkeypatch.setattr(submissions.time, "time", lambda: p["expiresAt"] + 1)
    with pytest.raises(campaigns.CampaignConflict):
        act(q, "confirm")
    assert not gw.writes


def test_boot_only_polls_own_unresolved_intents(ready, monkeypatch):
    from core.web.services.team_workflow.research_projects import (
        formal_team_workspace_root,
    )

    q, gw, r = ready
    scheduled = []
    gateway_root = formal_team_workspace_root(q.team).parent
    act(q, "prepare")
    gw.reply = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        act(q, "confirm")
    monkeypatch.setattr(
        submissions, "watch", lambda _, row: scheduled.append(row["intentId"])
    )
    with server_operator_scope("other", roles=("operator",)):
        submissions.recover(gateway_root, lambda: False)
    assert scheduled == []
    submissions.recover(gateway_root, lambda: False)
    assert scheduled == [KEY] and gw.writes == [KEY]
    gw.remote = {"status": "complete", "score": "0.0001", "ref": 102}
    assert act(q, "reconcile")["status"] == "mismatch"
    r.start(q._view().snapshotId, "conflict-check")
    state = r.step()
    assert state["reason"] == "score_discrepancy" and state["budget"]["calls"] == 0


def test_real_sdk_protocol_uses_marker_bytes_and_only_the_returned_id():
    from pathlib import Path
    from types import SimpleNamespace

    from core.research.kaggle import account_worker as worker

    req = {
        "account": worker._digest(b"demo"),
        "operation": "inspect",
        "intentId": KEY,
        "ref": None,
        "csvSha256": worker._digest(DATA),
    }
    mark = "vbl-" + KEY + "-" + req["csvSha256"]
    selected = SimpleNamespace(
        description=mark,
        ref=76,
        status=SimpleNamespace(name="COMPLETE"),
        public_score="23.1200",
    )
    other = SimpleNamespace(description="a later unrelated upload", ref=800)
    calls = []

    def get(ref):
        calls.append(ref)
        return selected

    def download(ref, path, **kwargs):
        assert ref == 76
        (Path(path) / "submission.csv").write_bytes(DATA)

    client = SimpleNamespace(
        get_config_value=lambda name: "demo",
        competition_submissions=lambda slug, page_size: [other, selected],
        competition_download_submission=download,
        get_submission=get,
    )
    assert worker.execute(client, req) == {
        "status": "complete",
        "score": "23.1200",
        "ref": 76,
    }
    assert calls == [76]
    client.competition_submissions = lambda slug, page_size: [selected, selected]
    assert worker.execute(client, req) == {"status": "unknown"}
    client.competition_submissions = lambda slug, page_size: [selected]
    client.competition_download_submission = lambda ref, path, **kwargs: (
        Path(path) / "file"
    ).write_bytes(b"wrong")
    assert worker.execute(client, req) == {"status": "unknown"}
    assert calls == [76]
    req["ref"] = 76
    assert worker.execute(client, req)["status"] == "complete"
    req["account"] = "0" * 64
    assert worker.execute(client, req)["status"] == "unknown"
    assert calls == [76, 76]


def test_sdk_send_exact_bytes_and_no_duplicate_on_unknown_reply(monkeypatch):
    import base64
    from pathlib import Path
    from types import SimpleNamespace

    from core.research.kaggle import account_worker as worker

    monkeypatch.delenv("KAGGLE_COMPETITION_SUBMISSION_MODEL_VERSION_ID", raising=False)
    writes = []

    def submit(path, description, slug, quiet):
        writes.append((Path(path).read_bytes(), description, slug))
        return SimpleNamespace(ref=98)

    client = SimpleNamespace(
        competitions_list=lambda search: SimpleNamespace(
            competitions=[SimpleNamespace(ref=URL, user_has_entered=True)]
        ),
        competition_get_submission_limits=lambda slug: SimpleNamespace(
            num_allowed_now=2
        ),
        competition_submit=submit,
        get_config_value=lambda name: "demo",
    )
    request = {
        "account": worker._digest(b"demo"),
        "operation": "send",
        "intentId": KEY,
        "data": base64.b64encode(DATA).decode(),
        "csvSha256": worker._digest(DATA),
    }
    assert worker.execute(client, request) == {"ref": 98, "status": "accepted"}
    request["data"] = ""
    assert worker.execute(client, request)["status"] == "rejected"
    assert writes == [(DATA, "vbl-" + KEY + "-" + worker._digest(DATA), SLUG)]


def test_writer_configuration_and_windows_command(monkeypatch):
    import ast
    from pathlib import Path

    from core.research.kaggle import account_worker

    monkeypatch.delenv("VIBELUTION_KAGGLE_WRITER", raising=False)
    assert not connection.configured()
    monkeypatch.setenv("VIBELUTION_KAGGLE_READER", "laptop")
    monkeypatch.setenv("VIBELUTION_KAGGLE_WRITER", "local")
    assert not connection.configured()
    monkeypatch.setenv("VIBELUTION_KAGGLE_WRITER", "laptop")
    assert connection.configured()
    cmd = connection._command("laptop")
    code = cmd[-1].split(" -I -c '", 1)[1][:-1].replace("''", "'")
    assert ast.dump(ast.parse(code)) == ast.dump(
        ast.parse(Path(account_worker.__file__).read_text())
    )
