"""Shared hot-file list contract tests.

``docs/standards/development-standard.md`` §7 (Shared Hot Files) is the single
authoritative enumeration of shared hot files.
``docs/agents/worktree-collaboration.md`` (``## Shared Files``) and
``docs/guides/ownership.md`` (``## 热文件``) must link back to that section and
to the merge matrix instead of re-enumerating paths.

These tests freeze the structure only (links resolve, no re-enumeration,
enumerated paths exist); they do not pin prose wording or the exact item count.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

PROJECT_ROOT = Path(__file__).resolve().parents[1]
STANDARD = PROJECT_ROOT / "docs" / "standards" / "development-standard.md"
COLLABORATION = PROJECT_ROOT / "docs" / "agents" / "worktree-collaboration.md"
OWNERSHIP = PROJECT_ROOT / "docs" / "guides" / "ownership.md"
MATRIX = PROJECT_ROOT / "tests" / "test_matrix.yaml"

STANDARD_SECTION_PREFIX = "7. Shared Hot Files"
STANDARD_SECTION_ANCHOR = "7-shared-hot-files"

MARKDOWN_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
# Extraction sanity bound: §7 currently enumerates more repo paths than this.
# It is not a pinned count; governance rounds may update it when §7 evolves.
MIN_ENUMERATED_REPO_PATHS = 8


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _section(text: str, heading_prefix: str) -> str:
    """Return the body of the ``## <heading_prefix>...`` section (up to the next level-2/3 heading)."""
    pattern = re.compile(
        rf"^## {re.escape(heading_prefix)}[^\n]*\n(.*?)(?=^###? |\Z)",
        re.MULTILINE | re.DOTALL,
    )
    match = pattern.search(text)
    assert match, f"section '## {heading_prefix}' not found"
    return match.group(1)


def _github_slug(heading: str) -> str:
    slug = heading.strip().lower()
    slug = re.sub(r"[^\w\- ]", "", slug)
    return slug.strip().replace(" ", "-")


def _heading_slugs(text: str) -> set[str]:
    slugs = set()
    for line in text.splitlines():
        match = re.match(r"^#{1,6} (.+?)\s*$", line)
        if match:
            slugs.add(_github_slug(match.group(1)))
    return slugs


def _standard_hot_file_items(text: str) -> list[str]:
    """Return the raw §7 bullet items with trailing punctuation and code-span backticks stripped."""
    items = []
    for line in _section(text, STANDARD_SECTION_PREFIX).splitlines():
        stripped = line.strip()
        if not stripped.startswith("- "):
            continue
        items.append(stripped[2:].strip().rstrip(".;").strip().strip("`").strip())
    return items


def _is_repo_path_item(item: str) -> bool:
    """Non-path entries (``live Git common-dir coordination registry``, resolved external
    ``<active-memory>/**`` state) contain spaces or angle-bracket placeholders."""
    bare = item.strip("`").strip()
    return bool(bare) and " " not in bare and not bare.startswith("<")


def _enumerated_repo_paths() -> set[str]:
    items = _standard_hot_file_items(_read(STANDARD))
    paths = {item.strip("`").strip() for item in items if _is_repo_path_item(item)}
    assert paths, "development-standard.md §7 bullet extraction failed"
    return paths


def _bullet_items(section: str) -> list[str]:
    return [
        line.strip()[2:].strip().rstrip(".;").strip().strip("`").strip()
        for line in section.splitlines()
        if line.strip().startswith("- ")
    ]


def _backticked_spans(section: str) -> set[str]:
    return set(re.findall(r"`([^`]+)`", section))


def test_standard_section_is_the_single_enumeration():
    text = _read(STANDARD)
    # _standard_hot_file_items asserts the §7 section exists via _section().
    assert _github_slug(STANDARD_SECTION_PREFIX) == STANDARD_SECTION_ANCHOR
    repo_paths = {item.strip("`").strip() for item in _standard_hot_file_items(text) if _is_repo_path_item(item)}
    assert len(repo_paths) >= MIN_ENUMERATED_REPO_PATHS, sorted(repo_paths)


def test_enumerated_hot_file_paths_exist_in_repo():
    for posix_path in sorted(_enumerated_repo_paths()):
        target = PROJECT_ROOT.joinpath(*PurePosixPath(posix_path).parts)
        assert target.exists(), f"hot file enumerated in development-standard.md §7 is missing: {posix_path}"


def test_hot_file_paths_are_not_reenumerated_in_linking_docs():
    forbidden = _enumerated_repo_paths()
    cases = [
        (COLLABORATION, "Shared Files"),
        (OWNERSHIP, "热文件"),
    ]
    for doc_path, heading_prefix in cases:
        section = _section(_read(doc_path), heading_prefix)
        leaked_bullets = sorted(set(_bullet_items(section)) & forbidden)
        assert not leaked_bullets, f"{doc_path.name} '{heading_prefix}' section re-enumerates hot files as bullets: {leaked_bullets}"
        leaked_spans = sorted(
            span for span in _backticked_spans(section) if span in forbidden
        )
        assert not leaked_spans, f"{doc_path.name} '{heading_prefix}' section re-enumerates hot files inline: {leaked_spans}"


def _local_link_targets(doc_path: Path, section: str) -> list[tuple[Path, str]]:
    targets: list[tuple[Path, str]] = []
    for raw in MARKDOWN_LINK_RE.findall(section):
        target = raw.strip()
        if not target or "://" in target or target.startswith("#"):
            continue
        file_part, _, anchor = target.partition("#")
        targets.append(((doc_path.parent / file_part).resolve(), anchor))
    return targets


def test_hot_file_sections_keep_resolving_authority_links():
    cases = [
        (COLLABORATION, "Shared Files"),
        (OWNERSHIP, "热文件"),
    ]
    matrix_text = _read(MATRIX)
    for doc_path, heading_prefix in cases:
        section = _section(_read(doc_path), heading_prefix)
        targets = _local_link_targets(doc_path, section)
        assert targets, f"{doc_path.name} '{heading_prefix}' section must keep its authority links"

        points_to_standard = [
            anchor
            for target, anchor in targets
            if target == STANDARD.resolve() and anchor == STANDARD_SECTION_ANCHOR
        ]
        assert points_to_standard, (
            f"{doc_path.name} '{heading_prefix}' section must link "
            f"development-standard.md §7 ({STANDARD_SECTION_ANCHOR})"
        )

        for target, anchor in targets:
            assert target.is_file(), f"{doc_path.name}: broken link target ({anchor or 'file'}): {target}"
            if anchor and target.suffix == ".md":
                assert anchor in _heading_slugs(_read(target)), (
                    f"{doc_path.name}: anchor #{anchor} does not match any heading in {target.name}"
                )

    ownership_section = _section(_read(OWNERSHIP), "热文件")
    matrix_targets = [target for target, _ in _local_link_targets(OWNERSHIP, ownership_section)]
    assert MATRIX.resolve() in matrix_targets, (
        "ownership.md '热文件' section must link tests/test_matrix.yaml high-frequency rules"
    )
    # Rule ids named in the section must exist in the merge matrix.
    rule_ids = {
        span
        for span in _backticked_spans(ownership_section)
        if re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+", span)
    }
    assert rule_ids, "ownership.md '热文件' section should name at least one matrix rule id"
    for rule_id in rule_ids:
        assert rule_id in matrix_text, f"matrix rule id named in ownership.md is missing from tests/test_matrix.yaml: {rule_id}"
