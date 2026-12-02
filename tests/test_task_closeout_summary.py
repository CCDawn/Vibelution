"""Post-merge human summary: layer buckets, effect action, auto-switch note.

The summary is read-only by contract and best-effort like the other
post-merge hooks: any internal failure costs a bounded stderr line and can
never change the closeout result.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import local_quality_gate as gate
from scripts import task_closeout as closeout


@pytest.fixture(autouse=True)
def valid_development_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(closeout, "validate_development_claim", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(closeout, "discover_manifest", lambda _context: None)


def context(tmp_path: Path) -> closeout.CloseoutContext:
    return closeout.CloseoutContext(
        main_root=tmp_path / "main",
        task_root=tmp_path / "task",
        branch="codex/test-task",
    )


def _stub_merged_closeout_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    merge_sha: str = "new-sha",
) -> None:
    """Everything around a successful closeout merge, without real git."""
    manifest = tmp_path / "manifest.json"
    monkeypatch.setattr(closeout, "resolve_context", lambda *_args, **_kwargs: context(tmp_path))
    monkeypatch.setattr(
        closeout,
        "acquire_integration_claim",
        lambda *_args, **_kwargs: "claim-int",
    )
    monkeypatch.setattr(
        gate,
        "run_closeout",
        lambda *_args, **_kwargs: gate.GateResult(outcome="passed", exit_code=0, manifest_path=manifest),
    )
    monkeypatch.setattr(
        gate,
        "verify_manifest",
        lambda *_args, **_kwargs: gate.GateResult(outcome="passed", exit_code=0, manifest_path=manifest),
    )
    monkeypatch.setattr(closeout, "merge_ff_only", lambda *_args, **_kwargs: merge_sha)
    monkeypatch.setattr(
        closeout,
        "release_claim",
        lambda _ctx, claim_id, *, status, reason: None,
    )
    monkeypatch.setattr(closeout, "cleanup_task_resources", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(closeout, "complete_agent", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(closeout, "prune_coordination", lambda *_args, **_kwargs: None)
    # Keep the sibling post-merge hooks quiet; the summary is what's under test.
    monkeypatch.setenv("VIBELUTION_CLOSEOUT_DISABLE_POST_MERGE_PREBUILD", "1")


# --- pure helpers ---------------------------------------------------------------


def test_summarize_changed_layers_names_only_nonempty_buckets() -> None:
    buckets = {
        "frontend": ["web/src/a.ts"],
        "backend": [],
        "desktop_shell": [],
        "version_projection": [],
        "non_runtime": ["docs/x.md", "tests/test_x.py"],
        "assistant_host": ["core/assistant_runtime/host.py"],
    }
    text = closeout._summarize_changed_layers(buckets)
    assert "前端界面 1 个文件" in text
    assert "文档/测试 2 个文件" in text
    assert "个人助理宿主 1 个文件" in text
    assert "后端" not in text
    assert closeout._summarize_changed_layers(None) == ""


@pytest.mark.parametrize(
    ("buckets", "clause"),
    [
        ({"frontend": ["web/a"], "backend": [], "desktop_shell": [], "version_projection": [], "non_runtime": []},
         "刷新工作台页面即可生效"),
        ({"frontend": [], "backend": ["core/x.py"], "desktop_shell": [], "version_projection": [], "non_runtime": []},
         "需重启后端才能生效"),
        ({"frontend": ["web/a"], "backend": ["core/x.py"], "desktop_shell": [], "version_projection": [], "non_runtime": []},
         "需重启后端才能生效"),
        ({"frontend": [], "backend": [], "desktop_shell": ["desktop/electron/main.ts"], "version_projection": [], "non_runtime": []},
         "需更换桌面壳才能生效"),
        ({"frontend": [], "backend": [], "desktop_shell": [], "version_projection": ["VERSION"], "non_runtime": ["docs/a.md"]},
         "无需任何动作"),
        ({"frontend": [], "backend": [], "desktop_shell": [], "version_projection": [], "non_runtime": [],
          "assistant_host": ["core/assistant_runtime/host.py"]},
         "重载个人助理即可生效"),
        ({"frontend": [], "backend": ["core/x.py"], "desktop_shell": [], "version_projection": [], "non_runtime": [],
          "assistant_host": ["core/assistant_runtime/host.py"]},
         "需重启后端并重载个人助理才能生效"),
    ],
)
def test_effect_action_priority_shell_then_backend_then_frontend(
    buckets: dict[str, list[str]], clause: str
) -> None:
    assert clause in closeout._effect_action_for_buckets(buckets)


def test_effect_action_assistant_host_reload_never_says_restart_backend() -> None:
    buckets = {
        "frontend": [],
        "backend": [],
        "desktop_shell": [],
        "version_projection": [],
        "non_runtime": [],
        "assistant_host": ["scripts/assistant_host.py"],
    }
    clause = closeout._effect_action_for_buckets(buckets)
    assert "重载个人助理" in clause
    assert "重启后端" not in clause


def test_effect_action_without_diff_points_to_report_script() -> None:
    assert "code_freshness_report" in closeout._effect_action_for_buckets(None)


# --- printed summary ------------------------------------------------------------


def test_print_summary_frontend_only_mentions_auto_switch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        closeout,
        "_merged_changed_paths",
        lambda _root, _old, _new: ["web/src/a.ts", "web/src/b.ts", "docs/note.md"],
    )
    monkeypatch.setattr(closeout, "_frontend_auto_switch_note", lambda _root: "前端自动切换：待执行。")

    closeout._print_post_merge_change_summary(
        context(tmp_path), old_sha="old", merge_sha="new", publish_payload=None
    )

    err = capsys.readouterr().err
    assert "前端界面 2 个文件" in err
    assert "刷新工作台页面即可生效" in err
    assert "前端自动切换：待执行。" in err


def test_print_summary_backend_change_skips_auto_switch_note(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        closeout,
        "_merged_changed_paths",
        lambda _root, _old, _new: ["core/web/services/x.py", "web/src/a.ts"],
    )
    monkeypatch.setattr(
        closeout, "_frontend_auto_switch_note",
        lambda _root: pytest.fail("auto-switch note must not run when backend changed"),
    )

    closeout._print_post_merge_change_summary(
        context(tmp_path), old_sha="old", merge_sha="new", publish_payload=None
    )

    err = capsys.readouterr().err
    assert "需重启后端才能生效" in err
    assert "前端自动切换" not in err


def test_print_summary_docs_only_needs_no_action(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        closeout,
        "_merged_changed_paths",
        lambda _root, _old, _new: ["docs/guides/a.md", "tests/test_a.py"],
    )

    closeout._print_post_merge_change_summary(
        context(tmp_path), old_sha="old", merge_sha="new", publish_payload=None
    )

    err = capsys.readouterr().err
    assert "无需任何动作" in err
    assert "前端自动切换" not in err


def test_print_summary_desktop_shell_reports_shell_replacement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        closeout,
        "_merged_changed_paths",
        lambda _root, _old, _new: ["desktop/electron/main.ts"],
    )

    closeout._print_post_merge_change_summary(
        context(tmp_path), old_sha="old", merge_sha="new", publish_payload=None
    )

    err = capsys.readouterr().err
    assert "需更换桌面壳才能生效" in err


def test_print_summary_assistant_host_only_reports_host_reload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Host-only changes must not tell the user to restart the backend."""
    monkeypatch.setattr(
        closeout,
        "_merged_changed_paths",
        lambda _root, _old, _new: ["core/assistant_runtime/host.py"],
    )

    closeout._print_post_merge_change_summary(
        context(tmp_path), old_sha="old", merge_sha="new", publish_payload=None
    )

    err = capsys.readouterr().err
    assert "个人助理宿主 1 个文件" in err
    assert "重载个人助理即可生效" in err
    assert "重启后端" not in err


def test_print_summary_notes_version_settlement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(closeout, "_merged_changed_paths", lambda _root, _old, _new: ["docs/a.md"])

    closeout._print_post_merge_change_summary(
        context(tmp_path), old_sha="old", merge_sha="new", publish_payload={"ok": True}
    )

    err = capsys.readouterr().err
    assert "版本结算" in err


def test_print_summary_survives_diff_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def exploding_diff(*_args, **_kwargs):
        raise RuntimeError("git diff unavailable")

    monkeypatch.setattr(closeout, "_merged_changed_paths", exploding_diff)

    closeout._print_post_merge_change_summary(
        context(tmp_path), old_sha="old", merge_sha="new", publish_payload=None
    )

    err = capsys.readouterr().err
    assert "无法读取变更文件清单" in err


def test_print_summary_noop_when_merge_does_not_advance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        closeout, "_merged_changed_paths",
        lambda _root, _old, _new: pytest.fail("must not diff when merge does not advance"),
    )

    closeout._print_post_merge_change_summary(
        context(tmp_path), old_sha="same", merge_sha="same", publish_payload=None
    )

    assert capsys.readouterr().err == ""


def test_frontend_auto_switch_note_reads_fingerprint_and_pointer(tmp_path: Path) -> None:
    main_root = tmp_path / "main"
    main_root.mkdir()
    # No fingerprint, no pointer: the note degrades to the "next startup" line.
    note = closeout._frontend_auto_switch_note(main_root)
    assert "下次启动工作台即用新界面" in note


# --- flow level: summary failure must not affect the merge result ----------------


def test_summary_failure_keeps_merged_clean(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stub_merged_closeout_flow(tmp_path, monkeypatch)
    monkeypatch.setattr(gate, "rev_parse", lambda root, spec: "old-sha")

    def exploding_diff(*_args, **_kwargs):
        raise RuntimeError("git diff exploded")

    monkeypatch.setattr(closeout, "_merged_changed_paths", exploding_diff)

    result = closeout.run_managed_closeout(
        tmp_path / "task",
        claim_id="claim-dev",
        agent_id="agent-test",
    )

    assert result.status == "merged_clean"
    assert result.exit_code == 0
    assert result.merged is True


def test_summary_runs_after_merge_in_flow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _stub_merged_closeout_flow(tmp_path, monkeypatch)
    monkeypatch.setattr(gate, "rev_parse", lambda root, spec: "old-sha")
    monkeypatch.setattr(
        closeout,
        "_merged_changed_paths",
        lambda _root, _old, _new: ["web/src/a.ts"],
    )

    result = closeout.run_managed_closeout(
        tmp_path / "task",
        claim_id="claim-dev",
        agent_id="agent-test",
    )

    assert result.status == "merged_clean"
    err = capsys.readouterr().err
    assert "合入影响摘要" in err
    assert "前端界面 1 个文件" in err
