from core.infrastructure.instance_display_name import (
    MAIN_SHORT_NAME,
    assign_instance_display_names,
    current_instance_display,
    instance_short_name_base,
    launcher_window_title,
    workbench_window_title,
)


def test_main_kind_uses_fixed_short_name():
    assert instance_short_name_base(kind="main", branch="main") == MAIN_SHORT_NAME
    assert workbench_window_title(MAIN_SHORT_NAME) == "Vibelution 工作台"
    assert launcher_window_title(MAIN_SHORT_NAME) == "Vibelution 启动管理"


def test_release_title_requires_release_directory_detached_branch_and_matching_commit():
    name = "branch+vibe-4905058f4"
    path = "/srv/releases/vibe-4905058f4"
    head = "4905058f4abc"
    assert workbench_window_title(name, path=path, branch="detached", head=head) == "Vibelution 工作台"
    for root, branch, sha in (
        (path, "detached", "deadbeef1234"),
        (path, "codex/check", head),
        ("/tmp/vibe-4905058f4", "detached", head),
        ("/srv/releases/vibe-x", "detached", head),
    ):
        assert workbench_window_title(name, path=root, branch=branch, head=sha) == "Vibelution 测试工作台"


def test_worktree_keeps_full_branch_name():
    assert (
        instance_short_name_base(
            kind="worktree",
            branch="codex/slot-supervisor-registry",
        )
        == "branch+codex/slot-supervisor-registry"
    )


def test_feat_task_keeps_codex_prefix():
    assert (
        instance_short_name_base(kind="worktree", branch="codex/feat-task")
        == "branch+codex/feat-task"
    )


def test_retired_uses_retired_prefix():
    assert instance_short_name_base(kind="retired", path_name="shell-only") == "retired+shell-only"


def test_detached_worktree_falls_back_to_path_name():
    assert (
        instance_short_name_base(
            kind="worktree",
            branch="detached",
            path_name="fix-composer-dialog-chrome",
        )
        == "branch+fix-composer-dialog-chrome"
    )


def test_pool_external_id_stays_out_of_short_name():
    items = [
        {
            "id": "worktree:c:/users/dev/codex-wt/nav-preview/vibelution",
            "kind": "worktree",
            "branch": "detached",
            "path": "C:/Users/dev/codex-wt/nav-preview/Vibelution",
            "current": False,
        }
    ]

    assign_instance_display_names(items)

    short_name = items[0]["shortName"]
    assert short_name == "branch+Vibelution"
    assert "/" not in short_name
    assert ":" not in short_name
    assert "\\" not in short_name


def test_assign_names_disambiguates_collisions_and_marks_current():
    items = [
        {"id": "main", "kind": "main", "branch": "main", "path": "", "current": True},
        {
            "id": "worktree:slot-supervisor-registry",
            "kind": "worktree",
            "branch": "codex/slot-supervisor-registry",
            "path": "C:/pool/slot-supervisor-registry",
            "current": False,
        },
        {
            "id": "worktree:slot-supervisor-s1s8-b",
            "kind": "worktree",
            "branch": "codex/slot-supervisor-registry",
            "path": "C:/pool/slot-supervisor-s1s8-b",
            "current": False,
        },
    ]

    assign_instance_display_names(items)

    assert items[0]["shortName"] == "main"
    assert items[0]["workbenchTitle"] == "Vibelution 工作台"
    assert items[0]["launcherTitle"] == "Vibelution 启动管理"
    assert items[1]["shortName"] == "branch+codex/slot-supervisor-registry"
    assert items[2]["shortName"] == "branch+codex/slot-supervisor-registry-2"
    assert current_instance_display(items)["workbenchTitle"] == "Vibelution 工作台"
