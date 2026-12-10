"""Freshness 校验必须把空文件（sizeBytes=0）当作命中，而不是缺失值。"""

from __future__ import annotations


def test_index_stays_fresh_with_empty_files(tmp_path, monkeypatch):
    from core.code_context_graph import service as graph_service

    root = tmp_path / "proj"
    (root / "core").mkdir(parents=True)
    (root / "core" / "__init__.py").write_text("", encoding="utf-8")
    (root / "core" / "mod.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")

    monkeypatch.setattr(graph_service, "index_path", lambda root=None: tmp_path / "index.json")
    monkeypatch.setattr(graph_service, "project_root", lambda: root)

    graph_service.build_index(force=True)
    payload = graph_service.load_or_build_index(verify_freshness=False)

    assert graph_service._is_index_fresh(payload) is True

    (root / "core" / "mod.py").write_text("def alpha():\n    return 12345\n", encoding="utf-8")
    assert graph_service._is_index_fresh(payload) is False
