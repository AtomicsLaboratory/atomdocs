from __future__ import annotations

import shutil
from pathlib import Path

from atomdocs import build
from atomdocs.content_artifact import (
    content_artifact_document,
    content_from_artifact,
)


ROOT = Path(__file__).resolve().parents[4]
EXAMPLE = ROOT / "fixtures" / "compiler-project"


def test_content_artifact_round_trips_typed_block_graph(tmp_path: Path) -> None:
    project = tmp_path / "project"
    shutil.copytree(
        EXAMPLE,
        project,
        ignore=shutil.ignore_patterns(
            "output", ".atomdocs", ".pytest_cache", "__pycache__"
        ),
    )
    result = build(project, write_artifacts=False)

    restored = content_from_artifact(
        content_artifact_document(result.content, project),
        project,
    )

    assert restored == result.content
    assert restored.resource("resource:architecture").path == (
        project / "assets" / "architecture.svg"
    )
