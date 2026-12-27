from pathlib import Path

import pytest

from atomdocs import IngestionError, MaterialProjectionRequest, MaterialSpec, file_source
from atomdocs_document_ingestion import project_material


def request(root: Path, source: Path) -> MaterialProjectionRequest:
    return MaterialProjectionRequest(
        root, "brief", MaterialSpec(
            title="Brief", content="materials/brief/content.md", dataset="inputs",
            source="source", projection="documents",
        ), file_source("source", source),
    )


def test_projection_refreshes_changed_source_and_tampered_content(tmp_path: Path) -> None:
    source = tmp_path / "source.txt"
    source.write_text("original source")
    project_material(request(tmp_path, source))
    content = tmp_path / "materials/brief/content.md"
    first_mtime = content.stat().st_mtime_ns
    project_material(request(tmp_path, source))
    assert content.stat().st_mtime_ns == first_mtime
    content.write_text("tampered cache")
    project_material(request(tmp_path, source))
    assert content.read_text() == "original source\n"
    source.write_text("changed source")
    project_material(request(tmp_path, source))
    assert content.read_text() == "changed source\n"


def test_unsupported_source_blocks_required_projection(tmp_path: Path) -> None:
    source = tmp_path / "source.unknownformat"
    source.write_bytes(b"opaque")
    with pytest.raises(IngestionError, match="source_only"):
        project_material(request(tmp_path, source))


def test_projection_rejects_symlink_outside_project(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "materials").symlink_to(outside, target_is_directory=True)
    source = root / "source.txt"
    source.write_text("source")
    with pytest.raises(IngestionError, match="escapes"):
        project_material(request(root, source))
    assert list(outside.iterdir()) == []
