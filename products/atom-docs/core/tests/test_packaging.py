"""Tests for production delivery bundle packaging in AtomDocs Core."""

from __future__ import annotations

import json
from pathlib import Path
import zipfile

import pytest

from atomdocs import PresentationError, pack_bundle
from atomdocs.fingerprints import fingerprint_bytes


def _create_mini_project(root: Path, *, with_bundles: bool = True) -> Path:
    (root / "data").mkdir(parents=True)
    (root / "drafts").mkdir(parents=True)
    (root / "inputs").mkdir(parents=True)
    (root / "presentation").mkdir(parents=True)
    (root / "inputs" / "approval.txt").write_text("立项纪要原件", encoding="utf-8")
    (root / "data" / "project.yaml").write_text("id: p1\nname: 测试可研项目\n", encoding="utf-8")
    (root / "domain.py").write_text(
        "from pydantic import BaseModel\n"
        "from atomdocs import DomainPlugin\n"
        "class Project(BaseModel):\n"
        "    id: str\n"
        "    name: str\n"
        "plugin = DomainPlugin(id='test-feas', models={'project': Project})\n",
        encoding="utf-8",
    )
    (root / "drafts" / "report.md").write_text(
        "# [[project.name]]\n\n"
        "| 费用项 | 金额 |\n"
        "| --- | --- |\n"
        "| 开发费 | 100 |\n"
        "| 合计 | 100 |\n",
        encoding="utf-8",
    )
    (root / "drafts" / "review.md").write_text("# 审校单\n\n核查通过。\n", encoding="utf-8")
    (root / "presentation" / "md.styles.yaml").write_text(
        "schema_version: '1'\ntarget_format: markdown\nregistered_styles:\n"
        "  h1: {element_types: [heading], native_id: atx}\n"
        "  p: {element_types: [paragraph], native_id: plain}\n"
        "  t: {element_types: [table], native_id: pipe-table}\n",
        encoding="utf-8",
    )
    (root / "presentation" / "bindings.yaml").write_text(
        "schema_version: '1'\nbindings:\n"
        "  kind:heading: h1\n"
        "  kind:paragraph: p\n"
        "  kind:table: t\n",
        encoding="utf-8",
    )
    bundles_yaml = (
        "bundles:\n"
        "  submission:\n"
        "    name: 测试送审交付包\n"
        "    output: dist/submission.zip\n"
        "    channel: main\n"
        "    extra_builds:\n"
        "      - draft: review\n"
        "        channel: internal\n"
        "    attachments:\n"
        "      - source: inputs\n"
        "        target: 03-支撑材料\n"
        "        required: true\n"
        if with_bundles
        else ""
    )
    (root / "atomdocs.yaml").write_text(
        "schema_version: '2'\n"
        "domain: domain.py:plugin\n"
        "records:\n"
        "  project: data/project.yaml\n"
        "content:\n"
        "  entry_draft: report\n"
        "  drafts:\n"
        "    report: {title: 正式报告, source: drafts/report.md}\n"
        "    review: {title: 审校单, source: drafts/review.md}\n"
        "  slots:\n"
        "    project: {provider: project, model: project}\n"
        "presentations:\n"
        "  md: {target_format: markdown, renderer: markdown, output: dist/report.md, style_architecture: md}\n"
        "  review-md: {target_format: markdown, renderer: markdown, output: dist/review.md, style_architecture: md}\n"
        "channels:\n"
        "  main: {presentations: [md], default: md}\n"
        "  internal: {presentations: [review-md], default: review-md}\n"
        f"{bundles_yaml}"
        "style_architectures:\n"
        "  md: {target_format: markdown, registered_styles: presentation/md.styles.yaml, bindings: presentation/bindings.yaml}\n",
        encoding="utf-8",
    )
    return root


def test_pack_bundle_zip_is_deterministic_and_verifiable(tmp_path: Path) -> None:
    project = _create_mini_project(tmp_path / "proj")
    r1 = pack_bundle(project)
    r2 = pack_bundle(project)
    assert r1.output_path.is_file()
    assert r1.fingerprint == r2.fingerprint

    with zipfile.ZipFile(r1.output_path) as zf:
        names = set(zf.namelist())
        assert "01-正式报告/report.md" in names
        assert "03-支撑材料/approval.txt" in names
        assert "04-审校与溯源/review.md" in names
        assert "04-审校与溯源/validation-report.json" in names
        assert "manifest.json" in names
        assert "README-交付说明.txt" in names
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        for entry in manifest["entries"]:
            assert fingerprint_bytes(zf.read(entry["path"])) == entry["fingerprint"]


def test_pack_bundle_directory_mode_and_missing_attachment_error(tmp_path: Path) -> None:
    project = _create_mini_project(tmp_path / "proj_dir", with_bundles=False)
    res = pack_bundle(project, output=project / "dist" / "out-dir", output_format="dir", attachments=("inputs",))
    assert res.output_path.is_dir()
    assert (res.output_path / "manifest.json").is_file()
    assert (res.output_path / "03-支撑材料" / "approval.txt").is_file()

    with pytest.raises(PresentationError, match="QG-BUNDLE-ATTACHMENT"):
        pack_bundle(project, attachments=("does-not-exist",))
