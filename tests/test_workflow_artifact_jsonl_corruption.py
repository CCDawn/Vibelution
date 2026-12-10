"""Artifact JSONL decoding and corruption boundaries."""

import json
from pathlib import Path

import pytest

from core.web.services.team_workflow.research_runtime.atomic_fs import CorruptWorkflowStoreError
from core.web.services.team_workflow.research_runtime.workflow_artifact_store import _read


def test_valid_artifact_jsonl_reads_unicode(tmp_path: Path) -> None:
    path = tmp_path / "artifacts.jsonl"
    path.write_bytes('{"name": "成果"}\n\n{"id": 2}\n'.encode("utf-8"))

    assert _read(path) == [{"name": "成果"}, {"id": 2}]


@pytest.mark.parametrize(
    ("contents", "cause_type"),
    [
        (b'{"id": 1}\n{broken\n', json.JSONDecodeError),
        (b'{"id": 1}\n\xff\n', UnicodeDecodeError),
    ],
    ids=["invalid-json", "invalid-utf8"],
)
def test_corrupt_artifact_jsonl_preserves_bytes(
    tmp_path: Path, contents: bytes, cause_type: type[Exception]
) -> None:
    path = tmp_path / "artifacts.jsonl"
    path.write_bytes(contents)

    with pytest.raises(CorruptWorkflowStoreError) as exc_info:
        _read(path)

    assert exc_info.value.path == str(path)
    assert isinstance(exc_info.value.cause, cause_type)
    assert exc_info.value.__cause__ is exc_info.value.cause
    assert path.read_bytes() == contents
