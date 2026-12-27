from pathlib import Path
import shutil

import pytest
import yaml

from atomdocs import build, ContentError


def make_project(tmp_path: Path, rows) -> Path:
    root = Path(__file__).resolve().parents[4]
    project = tmp_path / "project"
    shutil.copytree(root / "fixtures/compiler-project", project,
                    ignore=shutil.ignore_patterns(".atomdocs", "output", "__pycache__"))
    domain = project / "domain.py"
    text = domain.read_text()
    text = text.replace("\n\nROOT =", "\n\n    @computed_field\n    @property\n"
                        f"    def table(self) -> list:\n        return {rows!r}\n\nROOT =")
    domain.write_text(text.replace('policy_paths=(ROOT / "policies",),', 'policy_paths=(),'))
    manifest_path = project / "atomdocs.yaml"
    manifest = yaml.safe_load(manifest_path.read_text())
    manifest["content"]["slots"] = {"cells": {"provider": "project", "property": "table", "value_kind": "table_model"}}
    manifest["content"]["drafts"]["document"]["source"] = "drafts/table.blocks.yaml"
    manifest_path.write_text(yaml.safe_dump(manifest))
    (project / "drafts/table.blocks.yaml").write_text(yaml.safe_dump({
        "schema_version": "1", "blocks": [
            {"id": "data-table", "parent_id": "document", "kind": "table", "role": "table", "mode": "parametric", "content": "[[cells]]"},
        ]
    }))
    return project


def test_dynamic_table_survives_cache_round_trip_and_preserves_literal_cells(tmp_path):
    project = make_project(tmp_path, [["name", "value"], ["[[untrusted]]", None], ["total", 42]])
    first = build(project)
    second = build(project)
    expected = (("name", "value"), ("[[untrusted]]", ""), ("total", "42"))
    assert first.content.block("data-table").rows == expected
    assert second.content.block("data-table").rows == expected
    assert {ref.target for ref in second.content.block("data-table").references} == {"cells"}


@pytest.mark.parametrize("rows", [[], [["a", "b"], ["c"]]])
def test_dynamic_table_rejects_empty_or_ragged_data(tmp_path, rows):
    with pytest.raises(ContentError, match="QG-CONTENT-TABLE"):
        build(make_project(tmp_path, rows))
