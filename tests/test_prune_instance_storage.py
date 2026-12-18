import json
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

from scripts import prune_instance_storage as prune

PROJECT_ID = "proj-1"
DEVELOPER_MODE_EVIDENCE = Path("runtime") / "developer-mode" / "active.json"
FINGERPRINT_EVIDENCE = Path("runtime") / "running-code-fingerprint.json"
LEASE_EVIDENCE = Path("runtime") / "serving-frontend-leases" / "lease.json"


def _instance_dir(projects_home: Path, instance_id: str) -> Path:
    return projects_home / PROJECT_ID / "instances" / instance_id


def _make_instance(projects_home: Path, instance_id: str, *, size_kb: int = 1) -> Path:
    instance_dir = _instance_dir(projects_home, instance_id)
    (instance_dir / "logs").mkdir(parents=True, exist_ok=True)
    (instance_dir / "logs" / "conversations.jsonl").write_text(
        "x" * (size_kb * 1024), encoding="utf-8"
    )
    return instance_dir


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _write_evidence(instance_dir: Path, relative: Path, payload: object) -> None:
    _write_json(instance_dir / relative, payload)


def _write_state(
    instance_dir: Path, project_root: str, *, manager_pid: int = 0
) -> None:
    _write_json(
        instance_dir / prune.RUNTIME_MANAGER_STATE_RELATIVE_PATH,
        {"projectRoot": project_root, "managerPid": manager_pid},
    )


def _age(instance_dir: Path, days: float) -> None:
    stamp = time.time() - days * 86_400.0
    os.utime(instance_dir / "logs" / "conversations.jsonl", (stamp, stamp))


@pytest.fixture()
def projects_home(tmp_path: Path) -> Path:
    home = tmp_path / "projects"
    (home / PROJECT_ID / "instances").mkdir(parents=True)
    return home


def _verdicts(candidates: list[prune.InstanceCandidate]) -> dict[str, str]:
    return {item.instance_id: item.verdict for item in candidates}


def test_classifies_live_dead_and_unproven_by_recorded_root(
    projects_home: Path, tmp_path: Path
):
    live_root = tmp_path / "live-checkout"
    live_root.mkdir()
    live = _make_instance(projects_home, "aaaaaaaa")
    _write_state(live, str(live_root))

    dead = _make_instance(projects_home, "bbbbbbbb")
    _write_state(dead, str(tmp_path / "deleted-worktree"))

    _make_instance(projects_home, "cccccccc")

    candidates = prune.collect_candidates(projects_home)

    assert _verdicts(candidates) == {
        "aaaaaaaa": prune.LIVE,
        "bbbbbbbb": prune.DEAD,
        "cccccccc": prune.UNPROVEN,
    }


def test_daemon_held_instance_is_kept_even_when_root_is_gone(
    projects_home: Path, tmp_path: Path
):
    instance = _make_instance(projects_home, "dddddddd")
    _write_state(instance, str(tmp_path / "gone"), manager_pid=4242)

    alive = prune.collect_candidates(
        projects_home, process_alive=lambda pid: pid == 4242
    )
    assert _verdicts(alive) == {"dddddddd": prune.DAEMON_ALIVE}

    stopped = prune.collect_candidates(
        projects_home,
        process_alive=lambda pid: False,
        process_present=lambda pid: False,
    )
    assert _verdicts(stopped) == {"dddddddd": prune.DEAD}


def test_current_checkout_instance_is_protected(projects_home: Path, tmp_path: Path):
    instance = _make_instance(projects_home, "eeeeeeee")
    _write_state(instance, str(tmp_path / "gone"))

    candidates = prune.collect_candidates(
        projects_home, protected_instance_ids=frozenset({"eeeeeeee"})
    )

    assert _verdicts(candidates) == {"eeeeeeee": prune.PROTECTED}


def test_unproven_instances_are_only_reclaimed_with_an_explicit_age(
    projects_home: Path,
):
    old = _make_instance(projects_home, "11111111")
    _age(old, days=40)
    _make_instance(projects_home, "22222222")

    without_flag = prune.collect_candidates(projects_home)
    assert _verdicts(without_flag) == {
        "11111111": prune.UNPROVEN,
        "22222222": prune.UNPROVEN,
    }
    assert [item for item in without_flag if item.reclaimable] == []

    with_flag = prune.collect_candidates(projects_home, unproven_older_than_days=30)
    assert _verdicts(with_flag) == {
        "11111111": prune.UNPROVEN_STALE,
        "22222222": prune.UNPROVEN,
    }
    assert [item.instance_id for item in with_flag if item.reclaimable] == ["11111111"]


def test_dry_run_reports_without_deleting(projects_home: Path, tmp_path: Path):
    dead = _make_instance(projects_home, "33333333", size_kb=4)
    _write_state(dead, str(tmp_path / "gone"))

    result = prune.reclaim(prune.collect_candidates(projects_home), apply=False)

    assert result["removed"] == 1
    assert result["freedBytes"] >= 4 * 1024
    assert result["failed"] == []
    assert dead.is_dir()


def test_apply_removes_only_reclaimable_instances(projects_home: Path, tmp_path: Path):
    live_root = tmp_path / "still-here"
    live_root.mkdir()
    live = _make_instance(projects_home, "44444444")
    _write_state(live, str(live_root))

    dead = _make_instance(projects_home, "55555555")
    _write_state(dead, str(tmp_path / "gone"))

    unproven = _make_instance(projects_home, "66666666")

    result = prune.reclaim(prune.collect_candidates(projects_home), apply=True)

    assert result["removed"] == 1
    assert result["failed"] == []
    assert dead.is_dir() is False
    assert live.is_dir() is True
    assert unproven.is_dir() is True


def test_main_defaults_to_dry_run_and_keeps_everything(
    projects_home: Path, tmp_path: Path, capsys
):
    dead = _make_instance(projects_home, "77777777")
    _write_state(dead, str(tmp_path / "gone"))

    exit_code = prune.main(["--projects-home", str(projects_home), "--json"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "dry-run"
    assert payload["removed"] == 1
    assert payload["freedBytes"] > 0
    assert [item["instance_id"] for item in payload["reclaimable"]] == ["77777777"]
    assert dead.is_dir() is True


def test_apply_through_main_deletes_and_reports(
    projects_home: Path, tmp_path: Path, capsys
):
    dead = _make_instance(projects_home, "88888888")
    _write_state(dead, str(tmp_path / "gone"))

    exit_code = prune.main(["--projects-home", str(projects_home), "--apply", "--json"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["mode"] == "apply"
    assert payload["removed"] == 1
    assert dead.is_dir() is False


def test_project_id_filter_limits_the_scan(projects_home: Path, tmp_path: Path, capsys):
    other = projects_home / "proj-2" / "instances" / "99999999"
    other.mkdir(parents=True)
    _write_state(other, str(tmp_path / "gone"))

    dead = _make_instance(projects_home, "aaaa1111")
    _write_state(dead, str(tmp_path / "gone"))

    exit_code = prune.main(
        [
            "--projects-home",
            str(projects_home),
            "--project-id",
            PROJECT_ID,
            "--apply",
            "--json",
        ]
    )

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert [item["instance_id"] for item in payload["reclaimable"]] == ["aaaa1111"]
    assert payload["removed"] == 1
    assert dead.is_dir() is False
    assert other.is_dir() is True


def test_main_never_touches_the_current_checkout_instance(
    projects_home: Path, tmp_path: Path, capsys
):
    protected_id = prune.instance_id_for_project(prune.REPO_ROOT)
    instance = _make_instance(projects_home, protected_id, size_kb=2)
    _write_state(instance, str(tmp_path / "gone"))

    exit_code = prune.main(["--projects-home", str(projects_home), "--apply", "--json"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["removed"] == 0
    assert protected_id in payload["protectedInstanceIds"]
    assert instance.is_dir() is True


def test_json_report_stays_ascii_for_non_ascii_roots(
    projects_home: Path, tmp_path: Path, capsys
):
    """机器可读输出必须 ASCII：Windows 旧代码页与 CI 解析器都可能读它。"""

    instance = _make_instance(projects_home, "bbbb2222")
    _write_state(instance, str(tmp_path / "已删除的工作树"))

    exit_code = prune.main(["--projects-home", str(projects_home), "--json"])

    assert exit_code == 0
    raw = capsys.readouterr().out
    raw.encode("ascii")  # raises UnicodeEncodeError if any non-ASCII slipped through
    payload = json.loads(raw)
    assert payload["reclaimable"][0]["instance_id"] == "bbbb2222"


@pytest.mark.parametrize(
    "relative_path",
    [DEVELOPER_MODE_EVIDENCE, FINGERPRINT_EVIDENCE, LEASE_EVIDENCE],
)
def test_each_new_evidence_source_can_prove_a_root_live_or_dead(
    projects_home: Path, tmp_path: Path, relative_path: Path
):
    live_root = tmp_path / "live-root"
    live_root.mkdir()
    live = _make_instance(projects_home, "a1b2c3d4")
    _write_evidence(live, relative_path, {"projectRoot": str(live_root)})

    dead = _make_instance(projects_home, "deadbeef")
    _write_evidence(dead, relative_path, {"projectRoot": str(tmp_path / "gone")})

    candidates = prune.collect_candidates(projects_home)

    assert _verdicts(candidates) == {
        "a1b2c3d4": prune.LIVE,
        "deadbeef": prune.DEAD,
    }


def test_any_live_recorded_root_keeps_instance_and_reports_first_root(
    projects_home: Path, tmp_path: Path
):
    gone = tmp_path / "gone"
    live_root = tmp_path / "live-root"
    live_root.mkdir()

    mixed = _make_instance(projects_home, "1111aaaa")
    _write_state(mixed, str(gone))
    _write_evidence(mixed, LEASE_EVIDENCE, {"projectRoot": str(live_root)})

    all_gone = _make_instance(projects_home, "2222bbbb")
    _write_state(all_gone, str(gone))
    _write_evidence(
        all_gone,
        LEASE_EVIDENCE,
        {"projectRoot": str(tmp_path / "gone-2")},
    )

    by_id = {item.instance_id: item for item in prune.collect_candidates(projects_home)}

    assert by_id["1111aaaa"].verdict == prune.LIVE
    assert by_id["1111aaaa"].project_root == str(gone)
    assert by_id["2222bbbb"].verdict == prune.DEAD
    assert by_id["2222bbbb"].project_root == str(gone)


def test_lease_glob_scans_all_json_leases_and_ignores_non_json(
    projects_home: Path, tmp_path: Path
):
    live_root = tmp_path / "live-root"
    live_root.mkdir()

    dead = _make_instance(projects_home, "1111cccc")
    _write_state(dead, str(tmp_path / "gone"))
    _write_evidence(
        dead,
        Path("runtime") / "serving-frontend-leases" / "01.json",
        {"projectRoot": str(tmp_path / "gone-2")},
    )
    _write_evidence(
        dead,
        Path("runtime") / "serving-frontend-leases" / "notes.txt",
        {"projectRoot": str(live_root)},
    )

    live = _make_instance(projects_home, "1111dddd")
    _write_state(live, str(tmp_path / "gone"))
    _write_evidence(
        live,
        Path("runtime") / "serving-frontend-leases" / "01.json",
        {"projectRoot": str(tmp_path / "gone-2")},
    )
    _write_evidence(
        live,
        Path("runtime") / "serving-frontend-leases" / "02.json",
        {"projectRoot": str(live_root)},
    )

    assert _verdicts(prune.collect_candidates(projects_home)) == {
        "1111cccc": prune.DEAD,
        "1111dddd": prune.LIVE,
    }


def test_recorded_roots_preserve_evidence_order_without_duplicates(
    projects_home: Path, tmp_path: Path
):
    first = tmp_path / "root-a"
    second = tmp_path / "root-b"
    third = tmp_path / "root-c"
    instance = _make_instance(projects_home, "3333cccc")
    _write_state(instance, str(first))
    _write_evidence(instance, DEVELOPER_MODE_EVIDENCE, {"projectRoot": str(second)})
    _write_evidence(instance, FINGERPRINT_EVIDENCE, {"projectRoot": str(first)})
    _write_evidence(
        instance,
        Path("runtime") / "serving-frontend-leases" / "01.json",
        {"projectRoot": str(third)},
    )
    _write_evidence(
        instance,
        Path("runtime") / "serving-frontend-leases" / "02.json",
        {"projectRoot": str(second)},
    )

    assert prune._recorded_roots(instance) == [str(first), str(second), str(third)]


def test_missing_or_unreadable_evidence_stays_unproven(
    projects_home: Path, tmp_path: Path
):
    _make_instance(projects_home, "4000aaaa")

    corrupt = _make_instance(projects_home, "4000bbbb")
    for relative in (
        prune.RUNTIME_MANAGER_STATE_RELATIVE_PATH,
        DEVELOPER_MODE_EVIDENCE,
        FINGERPRINT_EVIDENCE,
        LEASE_EVIDENCE,
    ):
        path = corrupt / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")

    non_object = _make_instance(projects_home, "4000cccc")
    _write_json(
        non_object / prune.RUNTIME_MANAGER_STATE_RELATIVE_PATH,
        ["not", "an", "object"],
    )

    unreadable = _make_instance(projects_home, "4000dddd")
    (unreadable / DEVELOPER_MODE_EVIDENCE).mkdir(parents=True)

    candidates = prune.collect_candidates(projects_home)

    assert _verdicts(candidates) == {
        "4000aaaa": prune.UNPROVEN,
        "4000bbbb": prune.UNPROVEN,
        "4000cccc": prune.UNPROVEN,
        "4000dddd": prune.UNPROVEN,
    }
    assert not any(item.reclaimable for item in candidates)


def test_recorded_pids_collect_known_fields_and_skip_invalid_values(
    projects_home: Path, tmp_path: Path
):
    gone = str(tmp_path / "gone")
    instance = _make_instance(projects_home, "5000aaaa")
    _write_state(instance, gone, manager_pid=100)
    _write_evidence(
        instance,
        DEVELOPER_MODE_EVIDENCE,
        {"projectRoot": gone, "launcherPid": "200", "pid": "not-a-pid"},
    )
    _write_evidence(
        instance,
        FINGERPRINT_EVIDENCE,
        {"projectRoot": gone, "pid": 300},
    )
    _write_evidence(
        instance,
        Path("runtime") / "serving-frontend-leases" / "a.json",
        {"projectRoot": gone, "pid": 100},
    )
    _write_evidence(
        instance,
        Path("runtime") / "serving-frontend-leases" / "b.json",
        {"projectRoot": gone, "launcherPid": 0, "pid": -5},
    )

    assert prune._recorded_pids(instance) == [100, 200, 300]


def test_process_is_present_treats_unverifiable_pids_as_running(monkeypatch):
    assert prune._process_is_present(0) is False
    assert prune._process_is_present(-1) is False

    monkeypatch.setitem(sys.modules, "psutil", None)
    assert prune._process_is_present(1234) is True

    fake_psutil = types.ModuleType("psutil")
    fake_psutil.pid_exists = lambda pid: pid == 1234
    monkeypatch.setitem(sys.modules, "psutil", fake_psutil)
    assert prune._process_is_present(1234) is True
    assert prune._process_is_present(1235) is False

    def broken_pid_exists(pid: int) -> bool:
        raise OSError("cannot inspect process")

    fake_psutil.pid_exists = broken_pid_exists
    assert prune._process_is_present(1234) is True


def test_recorded_pid_from_any_evidence_keeps_instance_alive(
    projects_home: Path, tmp_path: Path
):
    gone = str(tmp_path / "gone")

    def unexpected_manager_probe(pid: int) -> bool:
        raise AssertionError(f"unexpected runtime-manager probe for pid {pid}")

    via_launcher = _make_instance(projects_home, "5000bbbb")
    _write_state(via_launcher, gone, manager_pid=0)
    _write_evidence(
        via_launcher,
        DEVELOPER_MODE_EVIDENCE,
        {"projectRoot": gone, "launcherPid": 701},
    )

    via_generic_pid = _make_instance(projects_home, "5000cccc")
    _write_state(via_generic_pid, gone, manager_pid=0)
    _write_evidence(
        via_generic_pid,
        FINGERPRINT_EVIDENCE,
        {"projectRoot": gone, "pid": 702},
    )

    candidates = prune.collect_candidates(
        projects_home,
        process_alive=unexpected_manager_probe,
        process_present=lambda pid: pid in {701, 702},
    )

    assert _verdicts(candidates) == {
        "5000bbbb": prune.DAEMON_ALIVE,
        "5000cccc": prune.DAEMON_ALIVE,
    }


def test_live_manager_pid_protects_before_generic_pid_fallback(
    projects_home: Path, tmp_path: Path
):
    gone = str(tmp_path / "gone")
    instance = _make_instance(projects_home, "5000dddd")
    _write_state(instance, gone, manager_pid=4242)

    seen_present: list[int] = []
    candidates = prune.collect_candidates(
        projects_home,
        process_alive=lambda pid: pid == 4242,
        process_present=lambda pid: seen_present.append(pid) or False,
    )

    assert _verdicts(candidates) == {"5000dddd": prune.DAEMON_ALIVE}
    assert seen_present == []


def test_stale_recorded_pids_do_not_block_reclaim_forever(
    projects_home: Path, tmp_path: Path
):
    gone = str(tmp_path / "gone")
    instance = _make_instance(projects_home, "5000eeee")
    _write_state(instance, gone, manager_pid=111)
    _write_evidence(
        instance,
        DEVELOPER_MODE_EVIDENCE,
        {"projectRoot": gone, "launcherPid": 222},
    )
    _write_evidence(
        instance,
        FINGERPRINT_EVIDENCE,
        {"projectRoot": gone, "pid": 333},
    )

    seen_alive: list[int] = []
    seen_present: list[int] = []
    candidates = prune.collect_candidates(
        projects_home,
        process_alive=lambda pid: seen_alive.append(pid) or False,
        process_present=lambda pid: seen_present.append(pid) or False,
    )

    assert _verdicts(candidates) == {"5000eeee": prune.DEAD}
    assert seen_alive == [111]
    assert seen_present == [111, 222, 333]
    result = prune.reclaim(candidates, apply=False)
    assert result["removed"] == 1
    assert instance.is_dir() is True


def test_git_worktree_roots_parses_porcelain_and_ignores_metadata_lines(
    tmp_path: Path, monkeypatch
):
    repo_root = tmp_path / "main"
    repo_root.mkdir()
    linked_root = tmp_path / "linked worktree"
    linked_root.mkdir()
    calls: list[dict[str, object]] = []

    def fake_run(args, **kwargs):
        calls.append({"args": args, **kwargs})
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout=(
                f"worktree {repo_root}\n"
                "HEAD 0123456789abcdef\n"
                "branch refs/heads/main\n"
                "\n"
                f"worktree {linked_root}\n"
                "HEAD abcdef0123456789\n"
                "detached\n"
                "bare\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(prune, "resolve_git_executable", lambda: "git-test")
    monkeypatch.setattr(prune.subprocess, "run", fake_run)

    roots = prune.git_worktree_roots(repo_root)

    assert roots == {str(repo_root), str(linked_root)}
    assert len(calls) == 1
    call = calls[0]
    assert call["args"] == ["git-test", "worktree", "list", "--porcelain"]
    assert call["cwd"] == str(repo_root)
    assert call["capture_output"] is True
    assert call["check"] is False


def test_git_worktree_roots_returns_empty_when_git_poll_fails(
    tmp_path: Path, monkeypatch
):
    repo_root = tmp_path / "repo"
    repo_root.mkdir()
    monkeypatch.setattr(prune, "resolve_git_executable", lambda: "git-test")

    monkeypatch.setattr(
        prune.subprocess,
        "run",
        lambda args, **kwargs: subprocess.CompletedProcess(
            args=args, returncode=128, stdout="", stderr="not a git repository"
        ),
    )
    assert prune.git_worktree_roots(repo_root) == set()

    def missing_git(args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(prune.subprocess, "run", missing_git)
    assert prune.git_worktree_roots(repo_root) == set()


def test_protected_instance_ids_uses_git_worktree_listing_for_linked_checkout(
    tmp_path: Path, monkeypatch
):
    main_root = tmp_path / "main"
    linked_root = tmp_path / "linked worktree"
    main_root.mkdir()
    linked_root.mkdir()

    def fake_run(args, **kwargs):
        return subprocess.CompletedProcess(
            args=args,
            returncode=0,
            stdout=(
                f"worktree {main_root.as_posix()}\n"
                "HEAD 0123456789abcdef\n"
                "branch refs/heads/main\n"
                "\n"
                f"worktree {linked_root.as_posix()}\n"
                "HEAD abcdef0123456789\n"
                "branch refs/heads/codex/task\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(prune, "resolve_git_executable", lambda: "git-test")
    monkeypatch.setattr(prune.subprocess, "run", fake_run)
    monkeypatch.setattr(prune, "registry_project_roots", lambda: set())

    protected = prune.protected_instance_ids(main_root)

    assert protected == frozenset(
        {
            prune.instance_id_for_project(main_root),
            prune.instance_id_for_project(linked_root),
        }
    )


def test_protected_instance_ids_includes_main_linked_and_extra_roots(
    tmp_path: Path, monkeypatch
):
    main_root = tmp_path / "main"
    linked_root = tmp_path / "linked"
    extra_root = tmp_path / "extra"
    main_root.mkdir()
    linked_root.mkdir()
    monkeypatch.setattr(
        prune, "git_worktree_roots", lambda repo_root: {str(linked_root)}
    )
    monkeypatch.setattr(prune, "registry_project_roots", lambda: set())

    protected = prune.protected_instance_ids(main_root, extra_roots=[str(extra_root)])

    assert protected == frozenset(
        {
            prune.instance_id_for_project(main_root),
            prune.instance_id_for_project(linked_root),
            prune.instance_id_for_project(extra_root),
        }
    )


def test_protected_instance_ids_keeps_main_checkout_when_git_listing_fails(
    tmp_path: Path, monkeypatch
):
    main_root = tmp_path / "main"
    main_root.mkdir()
    monkeypatch.setattr(prune, "git_worktree_roots", lambda repo_root: set())
    monkeypatch.setattr(prune, "registry_project_roots", lambda: set())

    assert prune.protected_instance_ids(main_root) == frozenset(
        {prune.instance_id_for_project(main_root)}
    )


def test_registry_project_roots_reads_project_roots_from_slot_entries(
    tmp_path: Path, monkeypatch
):
    local_app_data = tmp_path / "local-app-data"
    _write_json(
        local_app_data / "Vibelution" / "instances.json",
        {
            "instances": {
                "slot-a": {"projectRoot": str(tmp_path / "root-a")},
                "slot-b": {"projectRoot": str(tmp_path / "root-b")},
                "slot-c": "not-a-dict",
                "slot-d": {"projectRoot": "   "},
                "slot-e": {"pid": 1},
            }
        },
    )
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))

    assert prune.registry_project_roots() == {
        str(tmp_path / "root-a"),
        str(tmp_path / "root-b"),
    }


def test_registry_project_roots_returns_empty_for_missing_or_invalid_registry(
    tmp_path: Path, monkeypatch
):
    local_app_data = tmp_path / "local-app-data"
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    registry_path = local_app_data / "Vibelution" / "instances.json"

    assert prune.registry_project_roots() == set()

    registry_path.parent.mkdir(parents=True, exist_ok=True)
    for raw in (
        "{not json",
        json.dumps(["not", "an", "object"]),
        json.dumps({"instances": []}),
    ):
        registry_path.write_text(raw, encoding="utf-8")
        assert prune.registry_project_roots() == set()

    registry_path.unlink()
    registry_path.mkdir()
    assert prune.registry_project_roots() == set()


def test_registry_roots_protect_only_existing_directories(
    tmp_path: Path, monkeypatch
):
    main_root = tmp_path / "main"
    main_root.mkdir()
    registry_live = tmp_path / "registry-live"
    registry_live.mkdir()
    registry_gone = tmp_path / "registry-gone"
    registry_file = tmp_path / "registry-file"
    registry_file.write_text("not a directory", encoding="utf-8")

    monkeypatch.setattr(prune, "git_worktree_roots", lambda repo_root: set())
    monkeypatch.setattr(
        prune,
        "registry_project_roots",
        lambda: {str(registry_live), str(registry_gone), str(registry_file)},
    )

    protected = prune.protected_instance_ids(main_root)

    assert prune.instance_id_for_project(main_root) in protected
    assert prune.instance_id_for_project(registry_live) in protected
    assert prune.instance_id_for_project(registry_gone) not in protected
    assert prune.instance_id_for_project(registry_file) not in protected


def test_main_protects_linked_worktree_and_registry_instances(
    projects_home: Path, tmp_path: Path, monkeypatch, capsys
):
    linked_root = tmp_path / "linked"
    linked_root.mkdir()
    registry_root = tmp_path / "registry-root"
    registry_root.mkdir()
    local_app_data = tmp_path / "local-app-data"
    _write_json(
        local_app_data / "Vibelution" / "instances.json",
        {"instances": {"slot": {"projectRoot": str(registry_root)}}},
    )
    monkeypatch.setenv("LOCALAPPDATA", str(local_app_data))
    monkeypatch.setattr(
        prune, "git_worktree_roots", lambda repo_root: {str(linked_root)}
    )

    linked_id = prune.instance_id_for_project(linked_root)
    registry_id = prune.instance_id_for_project(registry_root)
    dead_id = "9999aaaa"

    linked_instance = _make_instance(projects_home, linked_id)
    _write_state(linked_instance, str(tmp_path / "gone"))
    registry_instance = _make_instance(projects_home, registry_id)
    _write_state(registry_instance, str(tmp_path / "gone"))
    dead_instance = _make_instance(projects_home, dead_id)
    _write_state(dead_instance, str(tmp_path / "gone"))

    exit_code = prune.main(["--projects-home", str(projects_home), "--apply", "--json"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["removed"] == 1
    assert linked_id in payload["protectedInstanceIds"]
    assert registry_id in payload["protectedInstanceIds"]
    assert linked_instance.is_dir() is True
    assert registry_instance.is_dir() is True
    assert dead_instance.is_dir() is False


def test_protected_linked_worktree_instance_is_not_reclaimed_even_when_aged(
    projects_home: Path, tmp_path: Path, monkeypatch
):
    linked_root = tmp_path / "linked"
    linked_root.mkdir()
    linked_id = prune.instance_id_for_project(linked_root)
    instance = _make_instance(projects_home, linked_id)
    _age(instance, days=90)
    monkeypatch.setattr(
        prune, "git_worktree_roots", lambda repo_root: {str(linked_root)}
    )
    monkeypatch.setattr(prune, "registry_project_roots", lambda: set())

    protected = prune.protected_instance_ids(tmp_path / "main")
    result = prune.reclaim(
        prune.collect_candidates(
            projects_home,
            protected_instance_ids=protected,
            unproven_older_than_days=30,
        ),
        apply=True,
    )

    assert result["removed"] == 0
    assert instance.is_dir() is True
