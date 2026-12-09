import json
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

import pytest

from scripts.development_workspace.view import render


class Page(HTMLParser):
    def __init__(self, root: Path):
        super().__init__()
        output = render(root)
        assert output == root / "首页.html"
        self.source = output.read_text(encoding="utf-8")
        self.elements: list[tuple[str, dict]] = []
        self.feed(self.source)

    def attributes(self, tag: str) -> list[dict]:
        return [attributes for name, attributes in self.elements if name == tag]

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))


def _write(root: Path, relative: str, content: str = "") -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _json(root: Path, relative: str, value) -> Path:
    return _write(root, relative, json.dumps(value, ensure_ascii=False))


def _symlink(path: Path, target: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symbolic links unavailable: {exc}")


def test_home_links_documents_and_keeps_source_content_out_of_page(tmp_path):
    prototype = _write(tmp_path, "项目/数据 工作台/需求/原型 #1%.html", '<script>alert("prototype")</script>')
    requirement = _write(tmp_path, "项目/数据 工作台/需求/编辑需求.md", "这里是需求的原文。")
    project_memory = _write(tmp_path, "项目/数据 工作台/记忆/决策.md")
    preference = _write(tmp_path, "记忆/偏好/开发习惯.md")
    script = _write(tmp_path, "项目/数据 工作台/资源/原型.js")
    _write(tmp_path, "项目/数据 工作台/资源/未登记.log")
    _write(tmp_path, "项目/数据 工作台/资源/credentials/禁止展示.md")
    page = Page(tmp_path)

    links = page.attributes("a")
    assert {tmp_path / unquote(link["href"]) for link in links} == {
        prototype, requirement, project_memory, preference, script,
    }
    assert all(link["href"].startswith("./") for link in links)
    assert all((tmp_path / unquote(link["href"])).is_file() for link in links)
    prototype_link = next(link for link in links if link["href"].endswith(".html"))
    assert prototype_link == {
        "href": "./%E9%A1%B9%E7%9B%AE/%E6%95%B0%E6%8D%AE%20%E5%B7%A5%E4%BD%9C%E5%8F%B0/"
        "%E9%9C%80%E6%B1%82/%E5%8E%9F%E5%9E%8B%20%231%25.html",
        "target": "_blank",
        "rel": "noopener noreferrer",
    }
    assert "download" in next(link for link in links if link["href"].endswith(".js"))
    assert "prototype" not in page.source
    assert "这里是需求的原文" not in page.source
    assert "在原文件中编辑需求" in page.source
    assert "首页自动生成" in page.source
    assert "共享记忆与长期偏好" in page.source
    assert "项目记忆" in page.source


def test_metadata_is_rendered_as_text_and_never_injected_into_markup(tmp_path):
    _write(tmp_path, "项目/设计/界面 & 说明.html")
    try:
        _write(tmp_path, '项目/设计/原型 <img onerror="pwn">.html')
    except OSError:
        # Windows forbids the characters in this filename.
        pass
    _json(tmp_path, ".workspace/config.json", {"token": "just-for-testing"})
    _json(
        tmp_path, ".workspace/state.json",
        {"status": "error", "device": '<img src="https://invalid">', "message": "sensitive sync log"},
    )
    _json(
        tmp_path, "进度/设计.json",
        {
            "id": "design", "project": "设计", "title": '</p><script id="bad">bad</script>',
            "status": "running", "summary": "<img src=x onerror=bad>", "nextStep": "请审阅",
            "executor": "msa2", "updatedAt": "2026-12-09T07:30:00+00:00",
            "evidence": ["https://invalid/evidence", "项目/设计/界面 & 说明.html", "</ul><iframe>"],
        },
    )
    page = Page(tmp_path)

    assert "&lt;/p&gt;&lt;script id=&quot;bad&quot;&gt;" in page.source
    assert "&lt;img src=x onerror=bad&gt;" in page.source
    assert "界面 &amp; 说明.html" in page.source
    assert "进行中" in page.source
    assert "https://invalid/evidence" in page.source
    assert "&lt;/ul&gt;&lt;iframe&gt;" in page.source
    assert "just-for-testing" not in page.source
    assert "sensitive sync log" not in page.source
    assert page.attributes("script") == [{}]
    assert not any(page.attributes(tag) for tag in ("base", "iframe", "object", "embed", "img", "link"))
    assert not any("src" in attrs for _, attrs in page.elements)
    assert all(attrs["href"].startswith("./") for attrs in page.attributes("a"))
    assert any(attrs.get("http-equiv") == "refresh" and attrs.get("content") == "15"
               for attrs in page.attributes("meta"))


def test_missing_state_and_invalid_progress_remain_unregistered(tmp_path):
    _write(tmp_path, "项目/未登记/需求.md")
    _write(tmp_path, ".workspace/state.json", "{bad json")
    _write(tmp_path, "进度/已损坏.json", "{bad json")
    _json(tmp_path, "进度/数组.json", ["unsuitable"])
    _json(tmp_path, "进度/未知状态.json", {"project": "演示", "title": "新任务", "status": ["done"]})
    page = Page(tmp_path)

    assert "本机同步状态未知" in page.source
    assert "进度未登记" in page.source
    assert "项目未登记" in page.source
    assert "已损坏.json" in page.source
    assert "数组.json" in page.source
    assert "新任务 <span class=\"tag\">来源未登记" in page.source
    assert "已完成" not in page.source


@pytest.mark.parametrize("evidence", [None, [], [" ", "\t"], [None, True, 3], "单个字符串"])
def test_progress_without_a_valid_source_does_not_display_claimed_status(tmp_path, evidence):
    _json(
        tmp_path, "进度/未证实.json", {
            "id": "unverified", "project": "演示", "title": "待核对记录",
            "status": "completed", "summary": "自报已完成", "evidence": evidence,
        },
    )
    page = Page(tmp_path)

    assert "待核对记录 <span class=\"tag\">来源未登记" in page.source
    assert "已完成" not in page.source


def test_progress_displays_status_when_at_least_one_source_is_registered(tmp_path):
    _json(
        tmp_path, "进度/已证实.json", {
            "id": "verified", "project": "演示", "title": "有来源的记录",
            "status": "completed", "evidence": [True, " ", "验收记录"],
        },
    )
    page = Page(tmp_path)

    assert "有来源的记录 <span class=\"tag\">已完成" in page.source
    assert "<li>验收记录</li>" in page.source


@pytest.mark.parametrize(
    ("message", "expected_guidance"),
    [
        ("PATH_CASE_COLLISION", "先改成不同的临时名称并同步成功，再改成目标名称"),
        ("GIT_IDENTITY_REQUIRED", "配置 user.name 和 user.email"),
        ("UNSUPPORTED_PATH", "检查资料的文件名、目录和后缀"),
        ("FILE_TOO_LARGE", "缩小文件，或将大文件移出共享资料目录"),
        ("mistakenly stored raw Git output", "请重试同步"),
    ],
)
def test_sync_errors_show_recovery_guidance_instead_of_raw_message(tmp_path, message, expected_guidance):
    _json(tmp_path, ".workspace/state.json", {"status": "error", "message": message})
    page = Page(tmp_path)

    assert expected_guidance in page.source
    assert message not in page.source


@pytest.mark.parametrize(("offset", "show_worker_error"), [(-1, False), (0, False), (1, True)])
def test_worker_error_is_shown_only_after_last_success_and_preserves_state(tmp_path, offset, show_worker_error):
    success = datetime.now(UTC) - timedelta(seconds=5)
    state = _json(tmp_path, ".workspace/state.json", {"status": "synced", "lastSuccessAt": success.isoformat()})
    original = state.read_bytes()
    _json(
        tmp_path, ".workspace/worker-error.json",
        {"status": "error", "message": "<i>private error</i>", "updatedAt": (success + timedelta(seconds=offset)).isoformat()},
    )
    page = Page(tmp_path)

    assert ("后台任务出错，等待重试" in page.source) == show_worker_error
    assert "本机已与共享版本库同步" in page.source
    assert "private error" not in page.source
    assert state.read_bytes() == original


@pytest.mark.parametrize(
    ("age_seconds", "expected_status", "expected_label"),
    [
        (5, "synced", "本机已与共享版本库同步"),
        (120, "stale", "本机同步记录已陈旧"),
        (None, "unknown", "本机同步状态未知"),
    ],
)
def test_sync_freshness_uses_last_success_not_recent_poll(tmp_path, age_seconds, expected_status, expected_label):
    now = datetime.now(UTC)
    timestamp = (now - timedelta(seconds=age_seconds)).isoformat() if age_seconds is not None else "yesterday"
    _json(
        tmp_path, ".workspace/state.json",
        {"status": "synced", "updatedAt": now.isoformat(), "lastSuccessAt": timestamp},
    )
    page = Page(tmp_path)

    sync = next(attrs for attrs in page.attributes("p") if attrs.get("id") == "sync-status")
    assert sync["data-status"] == expected_status
    assert sync["data-stale-after"] == "90"
    assert expected_label in page.source
    assert "对端是否应用需核对回执" in page.source
    assert "window.setInterval(updateFreshness, 1000)" in page.source


def test_conflict_paths_remain_inside_workspace_and_preserve_existing_copies(tmp_path):
    _write(tmp_path, "项目/A/原文件.md")
    local = _write(tmp_path, "冲突/快照/本机 #1.md")
    remote = _write(tmp_path, "冲突/快照/共享 #1.md")
    base = _write(tmp_path, "冲突/快照/共同 #1.md")
    retained = _write(tmp_path, "历史/归档/原文件 #1.md")
    hidden = _write(tmp_path, ".workspace/secret.md")
    _json(
        tmp_path, ".workspace/state.json",
        {
            "status": "conflict",
            "conflicts": [
                {
                    "path": "项目/A/原文件.md", "kind": "modify/modify",
                    "localCopy": str(local.relative_to(tmp_path)), "remoteCopy": str(remote.relative_to(tmp_path)),
                    "baseCopy": str(base.relative_to(tmp_path)), "retainedCopy": str(retained.relative_to(tmp_path)),
                },
                {"path": "../elsewhere.md", "localCopy": "../elsewhere.md", "remoteCopy": str(hidden)},
                {"path": "javascript:alert('x')", "localCopy": "冲突/../.workspace/secret.md"},
            ],
        },
    )
    page = Page(tmp_path)

    hrefs = [tmp_path / unquote(link["href"]) for link in page.attributes("a")]
    assert set(hrefs) == {tmp_path / "项目/A/原文件.md", local, remote, base, retained}
    assert all(hrefs.count(path) == 2 for path in (local, remote, base, retained))
    assert "本机副本" in page.source
    assert "共享副本" in page.source
    assert "resolve --path" in page.source
    assert "--choice local|remote|edited" in page.source


def test_symlinks_to_outside_files_and_directories_are_ignored(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside_document = _write(tmp_path, "outside/外部原型.html")
    outside_state = _json(tmp_path, "outside/state.json", {"status": "error", "device": "external-device"})
    _symlink(workspace / "项目/A/符号原型.html", outside_document)
    _symlink(workspace / "项目/A/符号目录", outside_document.parent)
    _symlink(workspace / "记忆", outside_document.parent)
    _symlink(workspace / ".workspace/state.json", outside_state)
    _symlink(workspace / "冲突/链接.html", outside_document)

    page = Page(workspace)

    assert not page.attributes("a")
    assert "external-device" not in page.source
    assert all(name not in page.source for name in ("外部原型", "符号原型", "符号目录", "链接.html"))
    assert outside_document.exists()

    _symlink(tmp_path / "alias", workspace)
    with pytest.raises(ValueError, match="工作台目录"):
        render(tmp_path / "alias" / "项目")
