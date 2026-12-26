from __future__ import annotations

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from core.research.workflow.dawn_control import DawnControl

pytestmark = pytest.mark.integration

REQUIRED_KEYS = {"ok", "revision", "mode", "guidance", "active"}


def _status(control: DawnControl, request_id: str = "status") -> dict:
    return control.handle({"action": "status", "requestId": request_id})


def _command(
    control: DawnControl,
    action: str,
    request_id: str,
    expected_revision: int | None = None,
    **extra,
) -> dict:
    payload = {"action": action, "requestId": request_id}
    if expected_revision is not None:
        payload["expectedRevision"] = expected_revision
    payload.update(extra)
    return control.handle(payload)


def _at_barrier(barrier: threading.Barrier, action):
    barrier.wait(timeout=10)
    return action()


def _race_claim(db: Path, barrier: threading.Barrier) -> bool:
    return _at_barrier(barrier, lambda: DawnControl(db).claim("batch", 0))


def _race_pause(db: Path, barrier: threading.Barrier) -> dict:
    control = DawnControl(db)
    payload = {"action": "pause", "requestId": "pause-race", "expectedRevision": 0}
    return _at_barrier(barrier, lambda: control.handle(payload))


def test_status_is_read_only_and_refuses_foreign_sqlite(tmp_path: Path) -> None:
    db = tmp_path / "control.sqlite3"
    control = DawnControl(db)

    initial = _status(control)
    assert initial == {
        "ok": True,
        "revision": 0,
        "mode": "auto",
        "guidance": "",
        "active": None,
    }
    assert not db.exists()

    with_optional_revision = control.handle(
        {"action": "status", "requestId": "status-r", "expectedRevision": 99}
    )
    assert with_optional_revision == initial
    assert not db.exists()

    bad_revision = control.handle(
        {"action": "status", "requestId": "status-bad", "expectedRevision": True}
    )
    assert bad_revision["ok"] is False
    assert bad_revision["error"] == "invalid_expected_revision"
    assert not db.exists()

    zero = tmp_path / "zero.sqlite3"
    zero.touch()
    assert _status(DawnControl(zero))["mode"] == "auto"
    assert zero.stat().st_size == 0

    foreign = tmp_path / "foreign.sqlite3"
    connection = sqlite3.connect(str(foreign))
    connection.execute("CREATE TABLE ledger_entries (payload TEXT)")
    connection.execute("INSERT INTO ledger_entries VALUES ('keep-me')")
    connection.commit()
    connection.close()
    original = foreign.read_bytes()

    foreign_control = DawnControl(foreign)
    rejected = _status(foreign_control, "foreign-status")
    assert REQUIRED_KEYS <= rejected.keys()
    assert rejected["ok"] is False
    assert rejected["error"] == "unsupported_store"
    assert foreign_control.claim("batch", 0) is False
    assert foreign_control.finish("batch") is False
    assert _command(foreign_control, "pause", "foreign-pause", 0)["ok"] is False
    assert foreign.read_bytes() == original


def test_state_machine_guide_keeps_mode_and_only_return_leaves_manual(
    tmp_path: Path,
) -> None:
    control = DawnControl(tmp_path / "control.sqlite3")

    paused = _command(control, "pause", "pause-idle", 0)
    assert paused == {
        "ok": True,
        "revision": 1,
        "mode": "paused",
        "guidance": "",
        "active": None,
    }

    guided = _command(
        control,
        "guide",
        "guide-paused",
        1,
        guidance="先复核安全边界",
    )
    assert guided["ok"] is True
    assert guided["mode"] == "paused"
    assert guided["guidance"] == "先复核安全边界"
    assert guided["revision"] == 2

    resumed = _command(control, "resume", "resume-1", 2)
    assert resumed["ok"] is True
    assert resumed["mode"] == "auto"
    assert resumed["guidance"] == "先复核安全边界"
    assert resumed["revision"] == 3

    manual = _command(control, "takeover", "takeover-idle", 3)
    assert manual["ok"] is True
    assert manual["mode"] == "manual"
    assert manual["active"] is None
    assert manual["revision"] == 4

    for index, action in enumerate(("pause", "resume", "takeover")):
        rejected = _command(control, action, f"manual-reject-{index}", 4)
        assert rejected["ok"] is False
        assert rejected["error"] == "invalid_transition"
        assert rejected["mode"] == "manual"
        assert rejected["revision"] == 4

    guided_manual = _command(
        control, "guide", "guide-manual", 4, guidance="人工接管中"
    )
    assert guided_manual["ok"] is True
    assert guided_manual["mode"] == "manual"
    assert guided_manual["guidance"] == "人工接管中"
    assert guided_manual["revision"] == 5

    returned = _command(control, "return", "return-1", 5)
    assert returned["ok"] is True
    assert returned["mode"] == "auto"
    assert returned["guidance"] == "人工接管中"
    assert returned["revision"] == 6

    paused_again = _command(control, "pause", "pause-idle-2", 6)
    assert paused_again["mode"] == "paused"
    takeover_from_paused = _command(control, "takeover", "takeover-paused", 7)
    assert takeover_from_paused["ok"] is True
    assert takeover_from_paused["mode"] == "manual"
    assert takeover_from_paused["active"] is None
    assert takeover_from_paused["revision"] == 8

    final = _status(control)
    assert final["mode"] == "manual"
    assert final["revision"] == 8


def test_pause_mid_work_waits_for_matching_safe_point_and_reconnect(
    tmp_path: Path,
) -> None:
    db = tmp_path / "control.sqlite3"
    control = DawnControl(db)

    assert control.claim("", 0) is False
    assert control.claim("batch", True) is False
    assert control.claim("batch", -1) is False
    assert not db.exists()

    assert control.claim("batch-1", 0) is True
    claimed = _status(control)
    assert claimed == {
        "ok": True,
        "revision": 1,
        "mode": "auto",
        "guidance": "",
        "active": "batch-1",
    }

    assert control.claim("batch-2", 1) is False
    assert control.claim("batch-1", 1) is False
    assert control.claim("batch-2", 0) is False

    stale = _command(control, "pause", "pause-stale", 0)
    assert stale["ok"] is False
    assert stale["error"] == "stale_revision"
    assert stale["revision"] == 1
    assert stale["active"] == "batch-1"

    pausing = _command(control, "pause", "pause-active", 1)
    assert pausing == {
        "ok": True,
        "revision": 2,
        "mode": "pausing",
        "guidance": "",
        "active": "batch-1",
    }
    assert control.claim("batch-2", 2) is False

    reopened = DawnControl(db)
    assert _status(reopened) == pausing
    assert reopened.finish("other-batch") is False
    assert _status(reopened) == pausing

    assert reopened.finish("batch-1") is True
    safe = _status(reopened)
    assert safe == {
        "ok": True,
        "revision": 3,
        "mode": "paused",
        "guidance": "",
        "active": None,
    }
    assert reopened.finish("batch-1") is False

    resumed = _command(reopened, "resume", "resume-after-safe", 3)
    assert resumed["ok"] is True
    assert resumed["mode"] == "auto"
    assert resumed["revision"] == 4

    assert reopened.claim("batch-2", 4) is True
    assert reopened.finish("batch-2") is True
    done = _status(reopened)
    assert done["mode"] == "auto"
    assert done["active"] is None
    assert done["revision"] == 6


def test_takeover_and_reconnect_keep_owner_until_safe_point(tmp_path: Path) -> None:
    db = tmp_path / "control.sqlite3"
    control = DawnControl(db)

    assert control.claim("batch-a", 0) is True
    taking_over = _command(control, "takeover", "takeover-a", 1)
    assert taking_over == {
        "ok": True,
        "revision": 2,
        "mode": "taking_over",
        "guidance": "",
        "active": "batch-a",
    }

    guided = _command(
        control, "guide", "guide-takeover", 2, guidance="准备接管"
    )
    assert guided["ok"] is True
    assert guided["mode"] == "taking_over"
    assert guided["active"] == "batch-a"
    assert guided["guidance"] == "准备接管"
    assert guided["revision"] == 3

    reopened = DawnControl(db)
    assert _status(reopened) == guided
    assert reopened.claim("batch-other", 3) is False
    assert _command(reopened, "pause", "pause-taking-over", 3)["error"] == (
        "invalid_transition"
    )
    assert _command(reopened, "return", "return-too-early", 3)["error"] == (
        "invalid_transition"
    )
    assert reopened.finish("wrong-owner") is False
    assert _status(reopened) == guided

    assert reopened.finish("batch-a") is True
    manual = _status(reopened)
    assert manual == {
        "ok": True,
        "revision": 4,
        "mode": "manual",
        "guidance": "准备接管",
        "active": None,
    }
    for index, action in enumerate(("pause", "resume", "takeover")):
        rejected = _command(reopened, action, f"manual-block-{index}", 4)
        assert rejected["ok"] is False
        assert rejected["error"] == "invalid_transition"
        assert rejected["mode"] == "manual"

    returned = _command(reopened, "return", "return-manual", 4)
    assert returned["ok"] is True and returned["mode"] == "auto"
    assert returned["revision"] == 5

    assert reopened.claim("batch-b", 5) is True
    assert _command(reopened, "pause", "pause-b", 6)["mode"] == "pausing"
    assert _command(reopened, "takeover", "takeover-b", 7)["mode"] == "taking_over"
    assert reopened.finish("batch-b") is True
    assert _status(reopened)["mode"] == "manual"


def test_idempotent_replay_conflict_and_durable_request_log(tmp_path: Path) -> None:
    db = tmp_path / "control.sqlite3"
    control = DawnControl(db)

    first = _command(control, "pause", "req-pause", 0)
    assert first["ok"] is True and first["mode"] == "paused"
    assert control.handle({"action": "pause", "requestId": "req-pause", "expectedRevision": 0}) == first

    resumed = _command(control, "resume", "req-resume", 1)
    assert resumed["ok"] is True and resumed["mode"] == "auto"

    reopened = DawnControl(db)
    replay_after_restart = _command(reopened, "pause", "req-pause", 0)
    assert replay_after_restart == first
    assert _status(reopened)["revision"] == 2
    assert _status(reopened)["mode"] == "auto"

    conflict_revision = reopened.handle(
        {"action": "pause", "requestId": "req-pause", "expectedRevision": 1}
    )
    assert conflict_revision["ok"] is False
    assert conflict_revision["error"] == "request_id_conflict"
    assert conflict_revision["revision"] == 2

    conflict_action = _command(reopened, "return", "req-pause", 2)
    assert conflict_action["ok"] is False
    assert conflict_action["error"] == "request_id_conflict"

    guided = _command(reopened, "guide", "req-guide", 2, guidance="保持当前边界")
    assert guided["ok"] is True and guided["guidance"] == "保持当前边界"
    assert guided["revision"] == 3
    assert _command(reopened, "guide", "req-guide", 2, guidance="保持当前边界") == guided

    conflict_guidance = _command(
        reopened, "guide", "req-guide", 2, guidance="另一条指导"
    )
    assert conflict_guidance["ok"] is False
    assert conflict_guidance["error"] == "request_id_conflict"
    assert _status(reopened)["guidance"] == "保持当前边界"

    stale = _command(reopened, "resume", "req-stale", 2)
    assert stale["ok"] is False and stale["error"] == "stale_revision"
    assert _command(reopened, "resume", "req-stale", 2) == stale
    stale_conflict = _command(reopened, "return", "req-stale", 3)
    assert stale_conflict["ok"] is False
    assert stale_conflict["error"] == "request_id_conflict"
    assert _status(reopened)["revision"] == 3

    connection = sqlite3.connect(str(db))
    try:
        count = connection.execute(
            "SELECT COUNT(*) FROM dawn_control_requests"
        ).fetchone()[0]
    finally:
        connection.close()
    assert count == 4


def test_invalid_fields_and_model_scope_are_rejected_without_side_effects(
    tmp_path: Path,
) -> None:
    db = tmp_path / "control.sqlite3"
    control = DawnControl(db)

    cases = [
        (None, "invalid_request"),
        ([], "invalid_request"),
        ({}, "unsupported_action"),
        ({"action": "run", "requestId": "r", "expectedRevision": 0}, "unsupported_action"),
        ({"action": "status"}, "invalid_request_id"),
        ({"action": "status", "requestId": ""}, "invalid_request_id"),
        ({"action": "status", "requestId": "   "}, "invalid_request_id"),
        ({"action": "status", "requestId": 1}, "invalid_request_id"),
        ({"action": "status", "requestId": "r" * 129}, "invalid_request_id"),
        (
            {"action": "pause", "requestId": "r", "guidance": "bad"},
            "unexpected_guidance",
        ),
        (
            {"action": "pause", "requestId": "r", "expectedRevision": 0, "guidance": None},
            "unexpected_guidance",
        ),
        ({"action": "guide", "requestId": "r", "expectedRevision": 0}, "invalid_guidance"),
        (
            {"action": "guide", "requestId": "r", "expectedRevision": 0, "guidance": " "},
            "invalid_guidance",
        ),
        (
            {"action": "guide", "requestId": "r", "expectedRevision": 0, "guidance": 1},
            "invalid_guidance",
        ),
        (
            {
                "action": "guide",
                "requestId": "r",
                "expectedRevision": 0,
                "guidance": "x" * 501,
            },
            "invalid_guidance",
        ),
        (
            {"action": "pause", "requestId": "r"},
            "missing_expected_revision",
        ),
        (
            {"action": "status", "requestId": "r", "expectedRevision": -1},
            "invalid_expected_revision",
        ),
    ]
    for revision in (True, False, 0.0, "0", -1):
        cases.append(
            (
                {"action": "pause", "requestId": "r", "expectedRevision": revision},
                "invalid_expected_revision",
            )
        )
    for field, value in (
        ("project", "other"),
        ("target", "dawn"),
        ("command", "ls"),
        ("extra", 1),
    ):
        cases.append(
            (
                {
                    "action": "pause",
                    "requestId": "r",
                    "expectedRevision": 0,
                    field: value,
                },
                "unsupported_field",
            )
        )

    for payload, expected_error in cases:
        response = control.handle(payload)
        assert REQUIRED_KEYS <= response.keys()
        assert response["ok"] is False
        assert response["error"] == expected_error
        assert response["revision"] == 0
        assert not db.exists()

    with pytest.raises(ValueError):
        DawnControl(":memory:")
    with pytest.raises(ValueError):
        DawnControl("file:control.sqlite3")
    with pytest.raises(ValueError):
        DawnControl(db, busy_timeout_ms=0)


def test_concurrent_claims_have_exactly_one_winner(tmp_path: Path) -> None:
    db = tmp_path / "control.sqlite3"
    workers = 12
    barrier = threading.Barrier(workers)

    def attempt(task_id: str) -> bool:
        control = DawnControl(db)
        return _at_barrier(barrier, lambda: control.claim(task_id, 0))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(attempt, f"batch-{index}") for index in range(workers)]
        results = [future.result(timeout=15) for future in futures]

    assert sum(results) == 1
    winner_index = results.index(True)
    state = _status(DawnControl(db))
    assert state["revision"] == 1
    assert state["mode"] == "auto"
    assert state["active"] == f"batch-{winner_index}"


def test_race_between_claim_and_pause_has_single_winner(tmp_path: Path) -> None:
    for round_index in range(4):
        db = tmp_path / f"race-{round_index}.sqlite3"
        barrier = threading.Barrier(2)

        with ThreadPoolExecutor(max_workers=2) as pool:
            claim_future = pool.submit(_race_claim, db, barrier)
            pause_future = pool.submit(_race_pause, db, barrier)
            claimed = claim_future.result(timeout=15)
            paused = pause_future.result(timeout=15)

        state = _status(DawnControl(db))
        if claimed:
            assert paused["ok"] is False
            assert paused["error"] == "stale_revision"
            assert state["mode"] == "auto"
            assert state["active"] == "batch"
        else:
            assert paused["ok"] is True
            assert paused["mode"] == "paused"
            assert state["mode"] == "paused"
            assert state["active"] is None
        assert state["revision"] == 1


def test_concurrent_duplicate_requests_replay_once_and_conflict_reject(
    tmp_path: Path,
) -> None:
    identical_db = tmp_path / "identical.sqlite3"
    workers = 12
    barrier = threading.Barrier(workers)
    payload = {"action": "pause", "requestId": "same-id", "expectedRevision": 0}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(
                lambda: _at_barrier(
                    barrier, lambda: DawnControl(identical_db).handle(payload)
                )
            )
            for _ in range(workers)
        ]
        responses = [future.result(timeout=15) for future in futures]

    assert all(response["ok"] is True for response in responses)
    assert all(response == responses[0] for response in responses)
    assert responses[0]["mode"] == "paused"
    assert responses[0]["revision"] == 1
    assert _status(DawnControl(identical_db))["revision"] == 1
    connection = sqlite3.connect(str(identical_db))
    try:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM dawn_control_requests"
            ).fetchone()[0]
            == 1
        )
    finally:
        connection.close()

    conflict_db = tmp_path / "conflict.sqlite3"
    barrier = threading.Barrier(8)

    def guide(text: str) -> dict:
        item = {
            "action": "guide",
            "requestId": "conflicting-id",
            "expectedRevision": 0,
            "guidance": text,
        }
        return _at_barrier(
            barrier, lambda: DawnControl(conflict_db).handle(item)
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(guide, "A" if index % 2 == 0 else "B") for index in range(8)]
        results = [future.result(timeout=15) for future in futures]

    accepted = [result for result in results if result["ok"]]
    rejected = [result for result in results if not result["ok"]]
    assert accepted and rejected
    assert all(result["error"] == "request_id_conflict" for result in rejected)
    winning_texts = {result["guidance"] for result in accepted}
    assert len(winning_texts) == 1
    final = _status(DawnControl(conflict_db))
    assert final["guidance"] in {"A", "B"}
    assert final["guidance"] in winning_texts
    assert final["revision"] == 1


def test_lock_timeout_and_corruption_fail_closed_without_releasing_active(
    tmp_path: Path,
) -> None:
    db = tmp_path / "control.sqlite3"
    control = DawnControl(db)
    assert control.claim("batch", 0) is True

    blocker = sqlite3.connect(str(db), isolation_level=None, timeout=5)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        locked = DawnControl(db, busy_timeout_ms=50)
        started = time.monotonic()
        assert locked.finish("batch") is False
        assert locked.claim("other", 1) is False
        assert time.monotonic() - started < 5
        during_lock = _status(locked)
        assert during_lock["ok"] is True
        assert during_lock["mode"] == "auto"
        assert during_lock["active"] == "batch"
        assert during_lock["revision"] == 1
    finally:
        blocker.execute("ROLLBACK")
        blocker.close()

    time.sleep(0.15)
    still_owned = _status(DawnControl(db))
    assert still_owned["mode"] == "auto"
    assert still_owned["active"] == "batch"
    assert still_owned["revision"] == 1
    assert DawnControl(db).finish("batch") is True
    assert _status(DawnControl(db))["active"] is None

    corrupt = tmp_path / "corrupt.sqlite3"
    corrupt.write_bytes(b"not a sqlite database")
    original = corrupt.read_bytes()
    corrupt_control = DawnControl(corrupt)
    rejected = _status(corrupt_control)
    assert rejected["ok"] is False
    assert rejected["error"] == "store_error"
    assert corrupt_control.claim("batch", 0) is False
    assert corrupt_control.finish("batch") is False
    assert _command(corrupt_control, "pause", "corrupt-pause", 0)["ok"] is False
    assert corrupt.read_bytes() == original


_ROUND = "rnd_" + "a" * 32
_RELEASE = "1" * 64


def _review_file(control: DawnControl, revision: int = 0, **changes) -> Path:
    folder = control.path.with_name(control.path.name + ".reviews")
    folder.mkdir(exist_ok=True)
    p = folder / f"{_ROUND}.{revision}.json"
    entry = {
        "round": _ROUND,
        "revision": revision,
        "release": _RELEASE,
        "evidence": "2" * 64,
        "subject": "3" * 64,
        "review": "4" * 64,
        "verdict": "accept",
        "action": "main",
        "classification": "main",
        "agent": "author",
        "review_agent": "critic",
        "session": "first",
        "review_session": "second",
    }
    p.write_text(json.dumps({**entry, **changes}), encoding="utf-8")
    return p


def test_r4_requires_review_of_same_release_and_revision(tmp_path):
    control = DawnControl(tmp_path / "control.db")
    assert not control.claim(_ROUND, 0)
    assert not control.claim(_ROUND, 0, release_digest=_RELEASE)
    _review_file(control)
    assert not control.claim(_ROUND, 0)
    assert not control.claim(_ROUND, 0, release_digest="e" * 64)
    assert _status(control)["active"] is None
    assert control.claim(_ROUND, 0, release_digest=_RELEASE)
    assert control.finish(_ROUND)
    assert not control.claim(_ROUND, 2, release_digest=_RELEASE)
    assert _status(control)["revision"] == 2


@pytest.mark.parametrize(
    "change",
    [
        {"round": "rnd_" + "b" * 32},
        {"verdict": "hold"},
        {"action": "hold", "classification": "hold"},
        {"action": "main", "classification": "diagnose"},
        {"review_agent": "AUTHOR"},
        {"review_session": " first "},
        {"review": None},
        {"evidence": ""},
        {"subject": "stale"},
        {"release": "a" * 64},
    ],
)
def test_invalid_r4_review_does_not_change_state(tmp_path, change):
    control = DawnControl(tmp_path / "control.db")
    _review_file(control, **change)
    assert not control.claim(_ROUND, 0, release_digest=_RELEASE)
    assert _status(control)["revision"] == 0


def test_r4_review_fails_closed_after_guidance_and_on_corrupt_files(tmp_path):
    control = DawnControl(tmp_path / "control.db")
    p = _review_file(control)
    assert _command(control, "guide", "update", 0, guidance="review again")["ok"]
    assert not control.claim(_ROUND, 0, release_digest=_RELEASE)
    assert not control.claim(_ROUND, 1, release_digest=_RELEASE)
    p = p.rename(p.with_name(f"{_ROUND}.1.json"))
    assert not control.claim(_ROUND, 1, release_digest=_RELEASE)
    for raw in ("{", " " * 9000 + "{}", "[]", "null"):
        p.write_text(raw, encoding="utf-8")
        assert not control.claim(_ROUND, 1, release_digest=_RELEASE)
    assert not control.claim("rnd_../bad", 1, release_digest=_RELEASE)
    assert _status(control)["revision"] == 1
