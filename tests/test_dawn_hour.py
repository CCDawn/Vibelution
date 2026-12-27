"""Frozen hour-format experiment: the intervention, not the labels, reaches the worker."""

import pytest

from scripts import dawn_hour_probe as probe


def pool():
    rows = [{} for _ in range(64)]
    for i, idx in enumerate(probe.IDS):
        rows[idx] = {
            "kind": "hour_clear" if i < 4 else "hour_hit",
            "text": "第8天早8点，" + ("11点" if i < 4 else "8点") + "看书",
        }
    return rows


def test_interventions_preserve_every_other_character():
    cases = probe.variants(pool())
    assert len(cases) == 24
    assert cases[1]["text"] == "第8天早８点，１１点看书"
    assert cases[-1]["text"] == "第8天早八点，八点看书"
    assert len(cases[-1]["changes"]) == 2
    rows = pool()
    rows[probe.IDS[0]]["text"] += "11点"
    with pytest.raises(ValueError):
        probe.variants(rows)


def test_distinguish_uncertainty_from_format_sensitivity():
    assert probe.conclusion([[0, 0], [0, 0]], False) == "inconclusive"
    assert probe.conclusion([[1, 1], [0, 0]], False) == "inconclusive"
    assert probe.conclusion([[1, 1], [-1, -1]], False) == "inconclusive"
    assert probe.conclusion([[1, 1], [1, 1]], True) == "inconclusive"
    assert probe.conclusion([[1, 1], [1, 1]], False) == "format_sensitive"


@pytest.mark.parametrize("invalid", ["original", "order", "missing", "trace", "ok"])
def test_recount_checks_every_row_and_original(invalid):
    cases = probe.variants(pool())
    anchors = [{"original": [False] * 8} for _ in range(2)]
    streams = []
    for _lane in range(2):
        rows = []
        for i, case in enumerate(cases):
            events = [
                {"t": t, "user": None, "mode": "rest", "sent": False}
                for t in (1, 3, 5, 7)
            ]
            if case["condition"] != "original" and i >= 12:
                events[-1:] = [
                    {
                        "t": 7,
                        "user": None,
                        "mode": "speak",
                        "sent": True,
                        "generated": {"stop": "eos", "text": "提醒"},
                    },
                    {"t": 8, "user": None, "mode": "rest", "sent": False},
                ]
            rows.append(
                {
                    "i": i,
                    "user": case["text"],
                    "events": events,
                    "characters": len(case["text"]),
                    "lineEnd": 12,
                    "tokenCount": 13,
                }
            )
        streams.append({"rows": rows})
    if invalid == "order":
        streams[0]["rows"].reverse()
    if invalid == "missing":
        streams[1]["rows"].pop()
    if invalid == "trace":
        streams[0]["rows"][0]["events"].pop()
    if invalid in {"trace", "order", "missing"}:
        with pytest.raises(ValueError):
            probe.score(cases, streams, anchors)
        return
    if invalid == "original":
        anchors[0]["original"][0] = True
    summary = probe.score(cases, streams, anchors)
    assert summary["total"] == 48
    assert summary["counts"]["ctm"]["wide"]["hit"] == 4
    assert summary["verdict"] == (
        "inconclusive" if invalid == "original" else "format_sensitive"
    )


def test_missing_ack_never_replays_launch(tmp_path, monkeypatch):
    from scripts import research_dawn_hour as hour

    class Remote:
        calls = 0

        def dispatch(self, name, code):
            self.calls += 1
            raise TimeoutError

    remote = Remote()
    snap = {"idle": False, "exists": False, "root": False}
    monkeypatch.setattr(hour, "inspect_worker", lambda *_: snap)

    def step():
        return hour.lane_step(
            remote, tmp_path, {"release": "approved"}, 0, "code", {}, lambda: None
        )

    assert step() == "waiting_idle" and not list(tmp_path.iterdir())
    snap["idle"] = True
    with pytest.raises(TimeoutError):
        step()
    assert step() == "reconcile" and remote.calls == 1
    snap.update(ack={"name": "eval0", "sha": "other"}, source="other")
    with pytest.raises(ValueError):
        step()
    assert remote.calls == 1


def test_hold_or_shared_roles_cannot_approve():
    from scripts import research_dawn_hour as hour

    manifest = {"round": "r", "revision": 4, "evidence": "e"}
    vote = {
        "agent": "a",
        "session": "s",
        "reason": "ok",
        "verdict": "accept",
        "release": hour.sha(manifest),
    }
    peer = {**vote, "agent": "b", "session": "t"}
    for bad in (vote, {**peer, "verdict": "hold"}, {**peer, "release": "different"}):
        with pytest.raises(ValueError):
            hour.admission(manifest, [vote, bad])
    assert hour.admission(manifest, [vote, peer])["review_agent"] == "b"
