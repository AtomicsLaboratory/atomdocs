from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from atomdocs import DomainPlugin, IngestionError, MaterialSpec, PluginError, file_source
from atomdocs.contracts_content import ContentSpec
from atomdocs.ingestion import Dataset
from atomdocs.material_projection import project_materials


def test_core_import_and_project_load_require_no_format_implementation() -> None:
    root = Path(__file__).resolve().parents[4]
    subprocess.run(
        [sys.executable, "-c", '''
import sys
class FormatImportBlocker:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {
            'pypdf', 'openpyxl', 'docx', 'atomdocs_document_ingestion', 'atom_studio'
        }:
            raise RuntimeError(f'Core imported a format implementation: {fullname}')
sys.meta_path.insert(0, FormatImportBlocker())
import atomdocs
atomdocs.load_project(sys.argv[1])
''', str(root / "fixtures/compiler-project")],
        check=True, capture_output=True, text=True,
    )


def content_spec(**overrides):
    return ContentSpec(
        drafts={"report": {"title": "Report", "source": "report.md"}},
        materials={"brief": MaterialSpec(
            title="Brief", content="materials/brief/content.md",
            dataset="inputs", source="brief", **overrides,
        )},
    )


def test_material_dispatch_is_explicit_and_format_independent(tmp_path: Path) -> None:
    source_path = tmp_path / "source.opaque"
    source_path.write_bytes(b"adapter-owned bytes")
    source = file_source("brief", source_path)
    datasets = {"inputs": Dataset("inputs", (source,))}
    calls = []
    project_materials(tmp_path, content_spec(), datasets, {"custom": calls.append})
    assert calls == []
    project_materials(tmp_path, content_spec(projection="custom"), datasets, {"custom": calls.append})
    assert calls[0].source is source
    assert calls[0].material_id == "brief"
    assert calls[0].specification.content == "materials/brief/content.md"


def test_missing_projector_and_failed_projection_block_loading(tmp_path: Path) -> None:
    spec = content_spec(projection="unavailable")
    with pytest.raises(IngestionError, match="unknown material projector"):
        project_materials(tmp_path, spec, {}, {})
    source_path = tmp_path / "source.opaque"
    source_path.write_bytes(b"invalid format")
    datasets = {"inputs": Dataset("inputs", (file_source("brief", source_path),))}

    def failing_adapter(request):
        raise ValueError("unsupported format version")

    with pytest.raises(IngestionError, match="QG-INGESTION-MATERIAL.*unsupported format version"):
        project_materials(tmp_path, spec, datasets, {"unavailable": failing_adapter})


def test_plugin_rejects_invalid_material_projector() -> None:
    with pytest.raises(PluginError, match="invalid material projector"):
        DomainPlugin(id="domain", models={}, material_projectors={"bad": 123}).validate()
