from __future__ import annotations

import json
import shutil
import sys
import types
from dataclasses import asdict
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from atomdocs import (
    BuildSelection,
    ConnectorRunner,
    TargetDocument,
    build,
    create_generation_candidate,
    prepare_generation,
    template_tree_document,
    validate,
)
from atomdocs.contracts import DatasetSpec
from atomdocs.errors import (
    AnalysisError,
    ContentError,
    IngestionError,
    PolicyError,
    PresentationError,
    ProjectError,
    RecordError,
)
from atomdocs.fingerprints import fingerprint_value
from atomdocs.project import load_project


ROOT = Path(__file__).resolve().parents[4]
EXAMPLE = ROOT / "fixtures" / "compiler-project"


def project_copy(tmp_path: Path) -> Path:
    target = tmp_path / "project"
    shutil.copytree(
        EXAMPLE,
        target,
        ignore=shutil.ignore_patterns(
            "output", ".atomdocs", ".pytest_cache", "__pycache__"
        ),
    )
    return target


def load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def write_yaml(path: Path, value: dict) -> None:
    path.write_text(
        yaml.safe_dump(value, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )


def active_content_source(project: Path) -> Path:
    return project / "drafts" / "document" / "content.md"


def test_project_exports_are_parsed_fingerprinted_and_indexed(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    export_path = project / "runtime.yaml"
    export_path.write_text(
        "schema_version: '2'\npage:\n  title: Runtime page\n",
        encoding="utf-8",
    )
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["exports"] = {
        "page": {
            "kind": "atompage",
            "version": "2",
            "source": "runtime.yaml",
        }
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    loaded = load_project(project)
    exported = loaded.exports["page"]

    assert exported.kind == "atompage"
    assert exported.version == "2"
    assert exported.document["page"]["title"] == "Runtime page"
    assert exported.fingerprint.startswith("sha256:")
    asset = loaded.asset_index.asset("asset://project-export/page")
    assert asset.source == "runtime.yaml"
    assert asset.fingerprint.startswith("sha256:")

    result = build(project)
    provenance = json.loads(
        result.bundle.provenance_path.read_text(encoding="utf-8")
    )
    assert provenance["exports"] == [
        {
            "id": "page",
            "kind": "atompage",
            "version": "2",
            "source": "runtime.yaml",
            "media_type": "application/yaml",
            "fingerprint": exported.fingerprint,
        }
    ]

    first_bundle_fingerprint = result.bundle.fingerprint
    export_path.write_text(
        "schema_version: '2'\npage:\n  title: Updated runtime page\n",
        encoding="utf-8",
    )
    changed = build(project)

    assert changed.project.exports["page"].fingerprint != exported.fingerprint
    assert changed.bundle.fingerprint != first_bundle_fingerprint


def test_project_export_must_be_a_structured_local_document(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["exports"] = {
        "page": {
            "kind": "atompage",
            "source": "../outside.yaml",
        }
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    with pytest.raises(ProjectError, match="escapes the local project"):
        load_project(project)


def test_dataset_allows_same_filename_in_distinct_directory_sources() -> None:
    selected = DatasetSpec.model_validate(
        {
            "sources": {
                "first": "data/first/report.csv",
                "second": "data/second/REPORT.csv",
            }
        }
    )
    assert len(selected.sources) == 2


def test_file_source_can_declare_a_business_version_separate_from_bytes() -> None:
    selected = DatasetSpec.model_validate(
        {
            "sources": {
                "weekly": {
                    "kind": "file",
                    "path": "data/weekly.json",
                    "version": "2026-W33-r1",
                }
            }
        }
    )

    assert selected.sources["weekly"].version == "2026-W33-r1"


def test_dataset_rejects_duplicate_file_paths() -> None:
    with pytest.raises(
        ValidationError,
        match="dataset file source paths must be unique",
    ):
        DatasetSpec.model_validate(
            {
                "sources": {
                    "first": "data/first/report.csv",
                    "second": "DATA/FIRST/REPORT.csv",
                }
            }
        )


def test_build_compiles_data_content_and_markdown_artifact(tmp_path: Path) -> None:
    project = project_copy(tmp_path)

    result = build(project)

    assert result.policy.passed
    record = result.project.records["project"]
    object_ = result.project.objects["project"]
    assert object_.class_ is result.project.classes["project"]
    assert result.project.record_sequences["manifest-records"].records == (
        record,
    )
    assert result.quality.passed

    assert result.quality.gate("QG-DATA-CLASS", "project").passed
    assertion = next(
        item
        for item in result.policy.diagnostic_instances
        if item.assertion_id == "PROJECT-BUDGET-APPROVAL-ASSERTION"
    )
    assert assertion.actual == 80
    assert assertion.expected == 100
    assert assertion.trace == ("project.budget ≤ project.approved_budget",)
    assert assertion.evidence == ("project",)
    assert assertion.source.endswith("test_budget_obeys_approved_total")
    assert assertion.fingerprint.startswith("sha256:")
    assert result.quality.gate("QG-CONTENT-GRAPH").passed
    assert result.quality.gate(
        "QG-PRESENTATION-LOWERING",
        "markdown",
    ).passed
    assert result.quality.gate("QG-PRESENTATION-TARGET", "markdown").passed

    object_ = result.objects["project"]
    assert object_.class_.field("name").kind == "input"
    assert object_.class_.field("budget_display").kind == "computed"
    assert object_.budget_display == "80.00"
    assert object_.fingerprint.startswith("sha256:")
    budget = object_.property("budget")
    assert budget.id == "property:project#budget"
    assert budget.value == 80
    assert budget.object_id == object_.id
    assert budget.field is object_.class_.field("budget")
    assert budget.record_id == "project"
    assert budget.connector_run_id == "manifest-records"
    assert budget.fingerprint.startswith("sha256:")

    assert result.template.id == "drafts/document/content.md"
    assert result.template.graph.node("overview").realization_mode == "fixed"
    assert result.template.graph.node("budget").realization_mode == "parametric"
    assert result.content.slot("project").provider_id == "project"
    assert result.content.block("title").definition_id == "title"
    assert result.content.block("overview").parent_id == "title"
    assert result.content.block("owner").parent_id == "overview"
    assert result.content.block("title").slots == ("project",)
    assert [entry.block_id for entry in result.content.outline()] == [
        "title",
        "overview",
    ]
    assert [entry.depth for entry in result.content.outline()] == [1, 2]
    media = result.content.block("architecture")
    assert media.kind == "media"
    assert media.resource_id == "resource:architecture"
    resource = result.content.resource(media.resource_id)
    assert resource.media_type == "image/svg+xml"
    assert resource.fingerprint.startswith("sha256:")

    artifact = result.artifacts["markdown"]
    assert artifact.path == project / "output" / "report.md"
    assert artifact.target_format == "markdown"
    assert artifact.content_fingerprint == result.content.fingerprint
    assert artifact.fingerprint.startswith("sha256:")
    assert artifact.resource_fingerprints == (resource.fingerprint,)
    lowering = result.lowerings["markdown"]
    assert lowering.block("title").semantic_style == "document-title"
    assert lowering.block("title").physical_style == "atx"
    assert artifact.lowering_fingerprint == lowering.fingerprint
    assert result.targets["markdown"].lowering_fingerprint == lowering.fingerprint
    assert result.bundle is not None
    assert result.bundle.manifest_path.is_file()
    assert result.bundle.provenance_path.is_file()
    assert result.bundle.diagnostics_path.is_file()
    bundle_manifest = json.loads(
        result.bundle.manifest_path.read_text(encoding="utf-8")
    )
    assert bundle_manifest["bundle_fingerprint"] == result.bundle.fingerprint
    assert bundle_manifest["artifacts"][0]["fingerprint"] == artifact.fingerprint
    bundle_provenance = json.loads(
        result.bundle.provenance_path.read_text(encoding="utf-8")
    )
    assert result.bundle.artifacts[0].path.read_bytes() == artifact.path.read_bytes()
    rendered = artifact.path.read_text(encoding="utf-8")
    assert "## 项目概览" in rendered
    assert "责任团队：示例团队" in rendered
    assert "项目预算：80.00 万元" in rendered
    assert "![本地优先文档工程示例 编译架构](../assets/architecture.svg)" in rendered


def test_build_runs_static_analysis_incrementally_across_process_sessions(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)

    first = build(project)
    second = build(project)

    rule_keys = (
        "analysis-rule:atomdocs/safety/unclosed-wiki-link",
        "analysis-rule:atomdocs/content/media-alt-text",
    )
    assert first.analysis.rules == (
        "atomdocs/safety/unclosed-wiki-link",
        "atomdocs/content/media-alt-text",
    )
    assert first.analysis.execution.executed == rule_keys
    assert second.analysis.execution.executed == ()
    assert second.analysis.execution.reused == rule_keys
    assert all(
        second.analysis.execution.reasons[rule_key] == "clean"
        for rule_key in rule_keys
    )
    assert first.policy.execution is not None
    assert first.policy.execution.executed == ("policy:pytest-suite",)
    assert second.policy.execution is not None
    assert second.policy.execution.reused == ("policy:pytest-suite",)
    assert second.quality.gate(
        "QG-STATIC-ANALYSIS",
        "atomdocs/content/media-alt-text",
    ).passed


def test_clean_and_incremental_builds_are_semantically_and_byte_equivalent(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)

    cold = build(project)
    cold_targets = dict(cold.targets)
    cold_artifacts = {
        profile_id: artifact.path.read_bytes()
        for profile_id, artifact in cold.artifacts.items()
    }
    assert cold.bundle is not None
    cold_evidence = {
        "manifest": cold.bundle.manifest_path.read_bytes(),
        "provenance": cold.bundle.provenance_path.read_bytes(),
        "diagnostics": cold.bundle.diagnostics_path.read_bytes(),
    }

    warm = build(project)
    warm_targets = dict(warm.targets)
    warm_artifacts = {
        profile_id: artifact.path.read_bytes()
        for profile_id, artifact in warm.artifacts.items()
    }
    assert warm.bundle is not None
    warm_evidence = {
        "manifest": warm.bundle.manifest_path.read_bytes(),
        "provenance": warm.bundle.provenance_path.read_bytes(),
        "diagnostics": warm.bundle.diagnostics_path.read_bytes(),
    }

    shutil.rmtree(project / ".atomdocs" / "cache")
    clean_rebuild = build(project)
    clean_targets = dict(clean_rebuild.targets)
    clean_artifacts = {
        profile_id: artifact.path.read_bytes()
        for profile_id, artifact in clean_rebuild.artifacts.items()
    }
    assert clean_rebuild.bundle is not None
    clean_evidence = {
        "manifest": clean_rebuild.bundle.manifest_path.read_bytes(),
        "provenance": clean_rebuild.bundle.provenance_path.read_bytes(),
        "diagnostics": clean_rebuild.bundle.diagnostics_path.read_bytes(),
    }

    assert warm.analysis.execution.executed == ()
    assert cold_targets == warm_targets == clean_targets
    assert cold_artifacts == warm_artifacts == clean_artifacts
    assert cold_evidence == warm_evidence == clean_evidence
    assert cold.bundle.fingerprint == warm.bundle.fingerprint
    assert warm.bundle.fingerprint == clean_rebuild.bundle.fingerprint


def test_promoted_lint_blocks_artifact_publication(tmp_path: Path) -> None:
    project = project_copy(tmp_path)
    source = active_content_source(project)
    source.write_text(
        source.read_text(encoding="utf-8").replace(
            "![[[project.name]] 编译架构](assets/architecture.svg)",
            "![](assets/architecture.svg)",
        ),
        encoding="utf-8",
    )
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["analysis"] = {
        "rules": {"atomdocs/content/media-alt-text": "error"}
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    with pytest.raises(AnalysisError) as captured:
        build(project)

    diagnostics = captured.value.diagnostic_instances
    assert diagnostics[0].code == "atomdocs/content/media-alt-text"
    assert diagnostics[0].blocking is True
    assert not (project / "output" / "report.md").exists()


def test_content_only_project_builds_without_records_or_connectors(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    (project / "drafts" / "brief.md").write_text(
        "# 空白草稿\n\n安全措施尚待编写。\n",
        encoding="utf-8",
    )
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["datasets"] = {}
    manifest["connectors"] = {}
    manifest["records"] = {}
    manifest["policy"] = None
    manifest["content"] = {
        "entry_draft": "brief",
        "drafts": {
            "brief": {
                "title": "空白草稿",
                "source": "drafts/brief.md",
            }
        },
    }
    domain_path = project / "domain.py"
    domain_path.write_text(
        domain_path.read_text(encoding="utf-8").replace(
            '    policy_paths=(ROOT / "policies",),\n',
            "",
        ),
        encoding="utf-8",
    )
    write_yaml(project / "atomdocs.yaml", manifest)

    result = build(project, write_artifacts=False)

    assert result.entry_draft == "brief"
    assert result.instances == {}
    assert any(block.text == "空白草稿" for block in result.content.blocks)


def test_build_compiles_each_project_page_and_renders_entry_draft(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    (project / "drafts" / "notes.md").write_text(
        "<!-- atomdocs: id=notes-title role=document-title -->\n"
        "# 编制说明\n"
        "<!-- atomdocs: id=notes-body role=paragraph -->\n"
        "本页不进入默认 Artifact。\n",
        encoding="utf-8",
    )
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"].update(
        {
            "entry_draft": "report",
            "drafts": {
                "report": {
                    "title": "正式报告",
                    "title_translations": {"en": "Formal report"},
                    "folder": "报告",
                    "source": manifest["content"]["drafts"]["document"]["source"],
                },
                "notes": {
                    "title": "编制说明",
                    "title_translations": {"en": "Authoring notes"},
                    "folder": "工作区",
                    "source": "drafts/notes.md",
                },
            },
            "folder_translations": {
                "报告": {"en": "Reports"},
                "工作区": {"en": "Workspace"},
            },
            "slots": {
                "project": {
                    "provider": "project",
                    "model": "project",
                }
            },
        }
    )
    write_yaml(project / "atomdocs.yaml", manifest)

    result = build(project)

    assert result.entry_draft == "report"
    assert set(result.drafts) == {"report", "notes"}
    assert result.drafts["report"].title_translations == {"en": "Formal report"}
    assert result.project.manifest.content.folder_translations == {
        "报告": {"en": "Reports"},
        "工作区": {"en": "Workspace"},
    }
    assert any(
        block.text == "编制说明"
        for block in result.drafts["notes"].content.blocks
    )
    assert "编制说明" not in result.artifacts["markdown"].path.read_text(
        encoding="utf-8"
    )


def test_build_transcludes_one_realized_block_from_another_draft(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    source = active_content_source(project)
    source.write_text(
        source.read_text(encoding="utf-8")
        + "\n<!-- atomdocs: id=shared-risk role=paragraph -->\n"
        + "![[block:appendix#risk-summary]]\n",
        encoding="utf-8",
    )
    appendix = project / "drafts" / "appendix.md"
    appendix.write_text(
        "<!-- atomdocs: id=appendix-title role=chapter-heading -->\n"
        "# 附录\n\n"
        "<!-- atomdocs: id=risk-summary role=summary -->\n"
        "风险项目：[[project.name]]。\n",
        encoding="utf-8",
    )
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["drafts"]["appendix"] = {
        "title": "风险附录",
        "source": "drafts/appendix.md",
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    result = build(project)

    included = result.content.block("shared-risk")
    assert included.kind == "paragraph"
    assert included.text == "风险项目：本地优先文档工程示例。"
    assert included.origin is not None
    assert included.origin.draft_id == "appendix"
    assert included.origin.block_id == "risk-summary"
    assert included.origin.content_fingerprint == (
        result.drafts["appendix"].content.fingerprint
    )
    assert included.references[0].target == "project.name"
    assert "![[block:" not in result.artifacts["markdown"].path.read_text(
        encoding="utf-8"
    )
    assert included.text in result.artifacts["markdown"].path.read_text(
        encoding="utf-8"
    )
    provenance = json.loads(result.bundle.provenance_path.read_text(encoding="utf-8"))
    assert provenance["content"]["block_origins"] == [
        {
            "consumer_block_id": "shared-risk",
            "kind": "block",
            "draft_id": "appendix",
            "block_id": "risk-summary",
            "content_fingerprint": result.drafts["appendix"].content.fingerprint,
        }
    ]
    appendix.write_text(
        appendix.read_text(encoding="utf-8").replace("风险项目：", "更新风险："),
        encoding="utf-8",
    )
    rebuilt = build(project)
    assert rebuilt.content.fingerprint != result.content.fingerprint
    assert rebuilt.content.block("shared-risk").text == (
        "更新风险：本地优先文档工程示例。"
    )
    assert (
        rebuilt.content.block("shared-risk").origin.content_fingerprint
        == rebuilt.drafts["appendix"].content.fingerprint
    )


def test_build_transcludes_material_fragment_with_source_lineage(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    source_path = project / "data" / "source-brief.txt"
    source_path.write_text("权威材料原文件", encoding="utf-8")
    material_path = project / "materials" / "brief" / "content.md"
    material_path.parent.mkdir(parents=True)
    material_path.write_text(
        "<!-- atomdocs-source: paragraph:7 -->\n"
        "这是应直接转引的权威原文。\n",
        encoding="utf-8",
    )
    active_content_source(project).write_text(
        active_content_source(project).read_text(encoding="utf-8")
        + "\n<!-- atomdocs: id=quoted-background role=source-quote -->\n"
        + "![[material:brief#paragraph:7]]\n",
        encoding="utf-8",
    )
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["datasets"] = {
        "briefs": {
            "sources": {
                "brief-source": "data/source-brief.txt",
            }
        }
    }
    manifest["content"]["materials"] = {
        "brief": {
            "title": "建设背景材料",
            "content": "materials/brief/content.md",
            "dataset": "briefs",
            "source": "brief-source",
        }
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    result = build(project)

    quoted = result.content.block("quoted-background")
    assert quoted.text == "这是应直接转引的权威原文。"
    assert quoted.origin is not None
    assert quoted.origin.material_id == "brief"
    assert quoted.origin.fragment_id == "paragraph:7"
    assert quoted.origin.source_locator == "paragraph:7"
    assert quoted.origin.source_fingerprint == (
        result.project.datasets["briefs"].source("brief-source").fingerprint
    )
    provenance = json.loads(
        result.bundle.provenance_path.read_text(encoding="utf-8")
    )
    assert provenance["content"]["block_origins"][-1] == {
        "consumer_block_id": "quoted-background",
        "kind": "material",
        "material_id": "brief",
        "fragment_id": "paragraph:7",
        "source_locator": "paragraph:7",
        "source_fingerprint": quoted.origin.source_fingerprint,
        "content_fingerprint": quoted.origin.content_fingerprint,
        "fingerprint": quoted.origin.fingerprint,
    }


def test_build_transcludes_precise_material_text_span_and_table_cell(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    material_path = project / "materials" / "brief" / "content.md"
    material_path.parent.mkdir(parents=True)
    material_path.write_text(
        "<!-- atomdocs-source: paragraph:7 -->\n"
        "原文片段需要精确引用\n\n"
        "<!-- atomdocs-source: table:2 -->\n"
        "| 名称 | 金额 |\n"
        "| --- | --- |\n"
        "| 软件 | 120 |\n",
        encoding="utf-8",
    )
    content_source = active_content_source(project)
    content_source.write_text(
        content_source.read_text(encoding="utf-8")
        + "\n<!-- atomdocs: id=quoted-span role=source-quote -->\n"
        "![[material:brief#paragraph:7::text[2:6]]]\n\n"
        "<!-- atomdocs: id=quoted-cell role=source-quote -->\n"
        "![[material:brief#table:2::cell[1,0]]]\n",
        encoding="utf-8",
    )
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["materials"] = {
        "brief": {
            "title": "材料",
            "content": "materials/brief/content.md",
        }
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    result = build(project)

    span = result.content.block("quoted-span")
    cell = result.content.block("quoted-cell")
    assert span.text == "片段需要"
    assert span.kind == "paragraph"
    assert span.origin is not None
    assert span.origin.fragment_id == "paragraph:7"
    assert span.origin.projection == "text[2:6]"
    assert cell.text == "软件"
    assert cell.kind == "paragraph"
    assert cell.origin is not None
    assert cell.origin.fragment_id == "table:2"
    assert cell.origin.projection == "cell[1,0]"
    provenance = json.loads(
        result.bundle.provenance_path.read_text(encoding="utf-8")
    )
    assert provenance["content"]["block_origins"][-2]["projection"] == "text[2:6]"
    assert provenance["content"]["block_origins"][-1]["projection"] == "cell[1,0]"


def test_build_rejects_material_projection_outside_fragment_bounds(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    material_path = project / "materials" / "brief" / "content.md"
    material_path.parent.mkdir(parents=True)
    material_path.write_text(
        "<!-- atomdocs-source: paragraph:1 -->\n原文。\n",
        encoding="utf-8",
    )
    active_content_source(project).write_text(
        "![[material:brief#paragraph:1::text[0:20]]]\n",
        encoding="utf-8",
    )
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["materials"] = {
        "brief": {
            "title": "材料",
            "content": "materials/brief/content.md",
        }
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    with pytest.raises(
        ContentError,
        match="QG-CONTENT-SOURCE-REFERENCE.*Text Span exceeds",
    ):
        build(project)


def test_build_rejects_missing_material_fragment(tmp_path: Path) -> None:
    project = project_copy(tmp_path)
    material_path = project / "materials" / "brief" / "content.md"
    material_path.parent.mkdir(parents=True)
    material_path.write_text(
        "<!-- atomdocs-source: paragraph:1 -->\n原文。\n",
        encoding="utf-8",
    )
    active_content_source(project).write_text(
        "![[material:brief#paragraph:2]]\n",
        encoding="utf-8",
    )
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["materials"] = {
        "brief": {
            "title": "材料",
            "content": "materials/brief/content.md",
        }
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    with pytest.raises(
        ContentError,
        match="QG-CONTENT-SOURCE-REFERENCE.*unresolved source target",
    ):
        build(project)


def test_structured_references_resolve_definition_and_value_layers(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    active_content_source(project).write_text(
        active_content_source(project).read_text(encoding="utf-8")
        + "\n<!-- atomdocs: id=semantic-contract role=paragraph -->\n"
        "定义[[class:project|项目类]]与"
        "[[field:project#budget|预算字段]]；"
        "当前值为[[project.budget]]，"
        "作者表达[[预算 -> property:project#budget]]。\n",
        encoding="utf-8",
    )

    result = build(project)

    references = result.content.block("semantic-contract").references
    assert [reference.target_kind for reference in references] == [
        "class",
        "field",
        "property",
        "property",
    ]
    assert references[0].target_id == "class:project"
    assert references[1].target_id == "field:project#budget"
    assert references[2].target_id == "property:project#budget"
    assert references[2].target_fingerprint == (
        result.objects["project"].property("budget").fingerprint
    )
    assert dict(references[2].lineage) == {
        "class_id": "project",
        "field_id": "budget",
        "field_fingerprint": result.project.classes["project"]
        .field("budget")
        .fingerprint,
        "object_id": "project",
        "record_id": "project",
        "connector_run_id": "manifest-records",
        "source_refs": "record",
        "source_locators": "",
        "source_fingerprints": (
            "record="
            + dict(result.objects["project"].source_fingerprints)["record"]
        ),
    }
    provenance = json.loads(
        result.bundle.provenance_path.read_text(encoding="utf-8")
    )
    budget_evidence = next(
        item
        for item in provenance["content"]["references"]
        if item["target_id"] == "property:project#budget"
    )
    assert budget_evidence["target_kind"] == "property"
    assert budget_evidence["target_fingerprint"] == references[2].target_fingerprint


def test_build_transcludes_media_with_a_local_consuming_resource_id(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    source = active_content_source(project)
    source.write_text(
        source.read_text(encoding="utf-8")
        + "\n<!-- atomdocs: id=shared-diagram role=figure -->\n"
        + "![[block:appendix#diagram]]\n",
        encoding="utf-8",
    )
    appendix = project / "drafts" / "appendix.md"
    appendix.write_text(
        "<!-- atomdocs: id=diagram role=figure -->\n"
        "![编译架构](assets/architecture.svg)\n",
        encoding="utf-8",
    )
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["drafts"]["appendix"] = {
        "title": "架构附录",
        "source": "drafts/appendix.md",
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    result = build(project)

    included = result.content.block("shared-diagram")
    assert included.kind == "media"
    assert included.alt_text == "编译架构"
    assert included.resource_id == "resource:shared-diagram"
    resource = result.content.resource(included.resource_id)
    assert resource.source == "assets/architecture.svg"
    assert resource.fingerprint in result.artifacts["markdown"].resource_fingerprints


def test_build_rejects_missing_and_cyclic_block_transclusions(
    tmp_path: Path,
) -> None:
    missing_project = project_copy(tmp_path / "missing")
    missing_source = active_content_source(missing_project)
    missing_source.write_text(
        "<!-- atomdocs: id=missing role=paragraph -->\n"
        "![[block:unknown#summary]]\n",
        encoding="utf-8",
    )
    with pytest.raises(
        ContentError,
        match="QG-CONTENT-TRANSCLUSION.*target Draft not found",
    ):
        build(missing_project)

    cyclic_project = project_copy(tmp_path / "cycle")
    (cyclic_project / "drafts" / "first.md").write_text(
        "<!-- atomdocs: id=from-second -->\n"
        "![[block:second#from-first]]\n",
        encoding="utf-8",
    )
    (cyclic_project / "drafts" / "second.md").write_text(
        "<!-- atomdocs: id=from-first -->\n"
        "![[block:first#from-second]]\n",
        encoding="utf-8",
    )
    cyclic_manifest = load_yaml(cyclic_project / "atomdocs.yaml")
    cyclic_manifest["content"] = {
        "entry_draft": "first",
        "drafts": {
            "first": {"title": "第一稿", "source": "drafts/first.md"},
            "second": {"title": "第二稿", "source": "drafts/second.md"},
        },
    }
    write_yaml(cyclic_project / "atomdocs.yaml", cyclic_manifest)

    with pytest.raises(
        ContentError,
        match="QG-CONTENT-TRANSCLUSION.*cyclic Draft dependency",
    ):
        build(cyclic_project)


@pytest.mark.parametrize(
    ("target", "target_block", "message"),
    [
        (
            "block:document#title",
            None,
            "V1 requires a target in another Draft",
        ),
        (
            "block:appendix#unknown",
            {"id": "summary", "kind": "paragraph", "mode": "fixed", "content": "附录"},
            "target Block not found",
        ),
        (
            "block:appendix#document",
            {"id": "summary", "kind": "paragraph", "mode": "fixed", "content": "附录"},
            "document roots cannot be transcluded",
        ),
        (
            "block:appendix#generated-summary",
            {
                "id": "generated-summary",
                "kind": "paragraph",
                "mode": "generated",
                "content": "",
                "generation": {
                    "generator": "summary",
                    "instruction": "形成摘要",
                    "scope": {
                        "slots": [],
                        "blocks": [],
                        "resources": [],
                        "diagnostics": [],
                    },
                },
            },
            "cannot target a Generated Block",
        ),
    ],
)
def test_build_rejects_unsupported_v1_block_transclusion_targets(
    tmp_path: Path,
    target: str,
    target_block: dict | None,
    message: str,
) -> None:
    project = project_copy(tmp_path)
    active_content_source(project).write_text(
        "<!-- atomdocs: id=invalid-inclusion -->\n"
        f"![[{target}]]\n",
        encoding="utf-8",
    )
    if target_block is not None:
        appendix = project / "drafts" / "appendix.blocks.yaml"
        write_yaml(
            appendix,
            {
                "schema_version": "1",
                "template_id": "appendix",
                "blocks": [
                    {
                        "parent_id": "document",
                        "role": "paragraph",
                        **target_block,
                    }
                ],
            },
        )
        manifest = load_yaml(project / "atomdocs.yaml")
        manifest["content"]["drafts"]["appendix"] = {
            "title": "附录",
            "source": "drafts/appendix.blocks.yaml",
        }
        if target_block.get("mode") == "generated":
            manifest["generators"] = {
                "summary": {
                    "handler": "summary",
                    "version": "1",
                    "parameters": {},
                }
            }
        write_yaml(project / "atomdocs.yaml", manifest)

    with pytest.raises(ContentError, match=f"QG-CONTENT-TRANSCLUSION.*{message}"):
        build(project)


def test_build_selection_publishes_one_page_through_selected_channel_profile(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    (project / "drafts" / "notes.md").write_text(
        "<!-- atomdocs: id=title role=document-title -->\n"
        "# [[project.name]]\n\n"
        "<!-- atomdocs: id=notes-body role=paragraph -->\n"
        "这是选中的出版页面。\n",
        encoding="utf-8",
    )
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"].update(
        {
            "entry_draft": "report",
            "drafts": {
                "report": {
                    "title": "正式报告",
                    "source": manifest["content"]["drafts"]["document"]["source"],
                },
                "notes": {
                    "title": "编制说明",
                    "source": "drafts/notes.md",
                },
            },
        }
    )
    manifest["presentations"]["review"] = {
        **manifest["presentations"]["markdown"],
        "output": "output/review.md",
    }
    manifest["channels"] = {
        "review": {
            "presentations": ["markdown", "review"],
            "default": "review",
        }
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    result = build(
        project,
        selection=BuildSelection(
            draft_id="notes",
            channel_id="review",
            profile_ids=("review",),
        ),
    )

    assert result.entry_draft == "report"
    assert result.selected_draft_id == "notes"
    assert result.selected_channel_id == "review"
    assert result.selected_profile_ids == ("review",)
    assert set(result.artifacts) == {"review"}
    assert set(result.lowerings) == {"review"}
    assert "这是选中的出版页面" in result.artifacts["review"].path.read_text(
        encoding="utf-8"
    )
    profile = result.lowerings["review"].block("title")
    assert profile.style_selector == "role:document-title"
    assert profile.semantic_style == "document-title"
    assert profile.physical_style == "atx"
    assert profile.physical_properties == {"marker": "#"}


def test_build_rejects_slot_binding_unused_by_every_page(tmp_path: Path) -> None:
    project = project_copy(tmp_path)
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["slots"] = {"unused": {"provider": "project"}}
    write_yaml(project / "atomdocs.yaml", manifest)

    with pytest.raises(
        ContentError,
        match="slot bindings target variables absent from every Draft",
    ) as caught:
        build(project)

    assert caught.value.partial_project.root == project


def test_content_manifest_keeps_declared_empty_page_folders(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["folders"] = ["工作区", "工作区/草稿"]
    write_yaml(project / "atomdocs.yaml", manifest)

    result = build(project)

    assert result.project.manifest.content.folders == (
        "工作区",
        "工作区/草稿",
    )


def test_prior_build_artifact_can_be_explicitly_reingested_with_evidence(
    tmp_path: Path,
) -> None:
    producer = project_copy(tmp_path / "producer-root")
    producer_result = build(producer)
    assert producer_result.bundle is not None

    consumer = project_copy(tmp_path / "consumer-root")
    copied_bundle = consumer / "data" / "prior-bundle"
    shutil.copytree(producer_result.bundle.root, copied_bundle)
    domain_path = consumer / "domain.py"
    source = domain_path.read_text(encoding="utf-8")
    source = source.replace(
        "\n\nROOT = Path(__file__).parent",
        """

def extract_prior_artifact(sources):
    rendered = sources["prior-report"].read_text(encoding="utf-8")
    assert "本地优先文档工程示例" in rendered
    return ({
        "id": "project",
        "model": "project",
        "payload": {
            "name": "从前序制品形成的新项目",
            "budget": 80,
            "approved_budget": 100,
            "owner": "履约团队",
        },
        "source_refs": ("prior-report",),
    },)


ROOT = Path(__file__).parent""",
    )
    source = source.replace(
        'models={"project": Project},',
        'models={"project": Project},\n'
        '    connectors={"prior_artifact": extract_prior_artifact},',
    )
    domain_path.write_text(source, encoding="utf-8")
    manifest = load_yaml(consumer / "atomdocs.yaml")
    manifest["records"] = {}
    manifest["datasets"] = {
        "prior-delivery": {
            "sources": {
                "prior-report": {
                    "kind": "artifact",
                    "path": (
                        "data/prior-bundle/artifacts/markdown/report.md"
                    ),
                    "evidence": "data/prior-bundle/manifest.json",
                    "profile": "markdown",
                }
            }
        }
    }
    manifest["connectors"] = {
        "extract-prior-delivery": {
            "dataset": "prior-delivery",
            "handler": "prior_artifact",
        }
    }
    write_yaml(consumer / "atomdocs.yaml", manifest)

    result = build(consumer)

    source = result.project.datasets["prior-delivery"].source("prior-report")
    assert source.metadata.provenance["kind"] == "artifact"
    assert source.metadata.provenance["build_fingerprint"] == (
        producer_result.bundle.build_fingerprint
    )
    assert result.instances["project"].name == "从前序制品形成的新项目"


def test_pydantic_owns_intrinsic_class_invariants(tmp_path: Path) -> None:
    project = project_copy(tmp_path)
    record_path = project / "data" / "project.yaml"
    record = load_yaml(record_path)
    record["budget"] = 120
    write_yaml(record_path, record)

    with pytest.raises(RecordError, match="QG-DATA-CLASS"):
        build(project)

    assert not (project / "output" / "report.md").exists()


def test_pytest_policy_is_a_content_boundary_quality_gate(tmp_path: Path) -> None:
    project = project_copy(tmp_path)
    config_path = project / "policy.yaml"
    config = load_yaml(config_path)
    config["budget"]["maximum"] = 70
    write_yaml(config_path, config)

    with pytest.raises(PolicyError, match="QG-CONTENT-POLICY"):
        build(project)

    assert not (project / "output" / "report.md").exists()


def test_direct_cross_instance_policy_retains_pytest_evidence(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    policy_path = project / "policies/test_direct_warning.py"
    policy_path.write_text(
        """import pytest

@pytest.mark.atomdocs_policy(
    id="PROJECT-DIRECT-WARNING",
    title="项目预算触发直接预警",
    explanation="比较项目预算与测试预警阈值。",
    severity="warning",
    disposition="report",
    subject="project",
)
def test_direct_warning(instances, record_property):
    project = instances["project"]
    record_property("atomdocs_actual", {"budget": project.budget})
    record_property("atomdocs_expected", {"budget": 70})
    record_property("atomdocs_evidence", [project.id])
    pytest.fail("预算与当前复核阈值不一致", pytrace=False)
""",
        encoding="utf-8",
    )

    result = build(project)

    diagnostic = next(
        item
        for item in result.policy.diagnostics
        if item.assertion_id == "PROJECT-DIRECT-WARNING"
    )
    assert not diagnostic.passed
    assert diagnostic.severity == "warning"
    assert diagnostic.disposition == "report"
    assert diagnostic.message == "预算与当前复核阈值不一致"
    assert diagnostic.actual == {"budget": 80}
    assert diagnostic.expected == {"budget": 70}
    assert diagnostic.evidence == ("project",)
    document = diagnostic.as_dict()
    assert document["rule"] == {
        "kind": "policy-assertion",
        "id": "PROJECT-DIRECT-WARNING",
        "title": "项目预算触发直接预警",
        "explanation": "比较项目预算与测试预警阈值。",
        "location": document["rule"]["location"],
        "remediation": None,
    }
    assert document["location"]["resource"]["kind"] == "object"
    assert document["observations"][0]["actual"] == {"budget": 80}
    assert document["trace"][0]["kind"] == "evaluation"
    assert document["evidence_refs"][0]["id"] == "project"
    assert document["evidence_refs"][0]["location"]["resource"]["kind"] == "object"


def test_policy_assertion_requires_readable_marker_metadata(tmp_path: Path) -> None:
    project = project_copy(tmp_path)
    (project / "policies" / "test_unexplained.py").write_text(
        """import pytest

@pytest.mark.atomdocs_policy(
    id="PROJECT-UNEXPLAINED",
    severity="error",
    disposition="block",
    subject="project",
)
def test_unexplained(instances):
    assert instances["project"].budget > 0
""",
        encoding="utf-8",
    )

    with pytest.raises(
        PolicyError,
        match="missing readable metadata: title, explanation",
    ):
        build(project)


def test_explicit_slot_binding_handles_different_names(tmp_path: Path) -> None:
    project = project_copy(tmp_path)
    manifest_path = project / "atomdocs.yaml"
    manifest = load_yaml(manifest_path)
    template_path = active_content_source(project)
    template_path.write_text(
        "<!-- atomdocs: id=title -->\n# [[subject.name]]\n",
        encoding="utf-8",
    )
    manifest["content"]["slots"] = {"subject": "project"}
    write_yaml(manifest_path, manifest)

    result = build(project)

    assert result.content.slot("subject").provider_id == "project"
    assert result.content.block("title").slots == ("subject",)


def test_typed_slot_binds_one_instance_field_without_stringifying_early(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["slots"] = {
        "project_title": {
            "provider": "project",
            "value_kind": "rich_text",
            "field": "name",
        },
        "budget": {
            "provider": "project",
            "value_kind": "scalar",
            "field": "budget",
        },
    }
    write_yaml(project / "atomdocs.yaml", manifest)
    active_content_source(project).write_text(
        "<!-- atomdocs: id=title -->\n# [[project_title]]\n\n"
        "<!-- atomdocs: id=budget -->\n预算：[[budget]]\n",
        encoding="utf-8",
    )

    result = build(project)

    title_slot = next(
        slot for slot in result.template.slots if slot.id == "project_title"
    )
    assert title_slot.value_kind == "rich_text"
    binding = result.content.slot("project_title")
    assert binding.value_kind == "rich_text"
    assert binding.field_id == "name"
    assert result.content.block("title").text == "本地优先文档工程示例"
    assert result.content.block("budget").text == "预算：80.0"


def test_typed_slot_rejects_value_shape_mismatch(tmp_path: Path) -> None:
    project = project_copy(tmp_path)
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["slots"] = {
        "rows": {
            "provider": "project",
            "value_kind": "table_model",
            "field": "name",
        }
    }
    write_yaml(project / "atomdocs.yaml", manifest)
    active_content_source(project).write_text(
        "<!-- atomdocs: id=rows -->\n[[rows]]\n",
        encoding="utf-8",
    )

    with pytest.raises(ContentError, match="expected table_model"):
        build(project)


def test_explicit_model_binding_handles_different_record_id(tmp_path: Path) -> None:
    project = project_copy(tmp_path)
    manifest_path = project / "atomdocs.yaml"
    manifest = load_yaml(manifest_path)
    manifest["records"] = {"primary": {"file": "data/project.yaml", "model": "project"}}
    write_yaml(manifest_path, manifest)

    loaded = load_project(project)

    assert loaded.instances["primary"].name == "本地优先文档工程示例"
    assert loaded.instances["primary"].model.id == "project"


def test_dataset_connector_emits_json_record_sequence_from_mixed_resources(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    sources = {
        "brief": ("brief.docx", b"docx-source"),
        "slides": ("review.pptx", b"pptx-source"),
        "appendix": ("appendix.pdf", b"pdf-source"),
        "prices": ("prices.csv", b"item,price\nsteel,4200\n"),
    }
    for _, (name, content) in sources.items():
        (project / "data" / name).write_bytes(content)

    domain_path = project / "domain.py"
    domain_source = domain_path.read_text(encoding="utf-8")
    domain_source = domain_source.replace(
        "\n\nROOT = Path(__file__).parent",
        """

class SourceDocument(BaseModel):
    title: str
    media_type: str


def extract_dataset(resources):
    expected = {"brief", "slides", "appendix", "prices"}
    assert set(resources) == expected
    return (
        {
            "id": "project",
            "model": "project",
            "payload": {
                "name": "异构资源可研项目",
                "budget": 80,
                "approved_budget": 100,
                "owner": "示例团队",
            },
            "source_refs": tuple(sorted(resources)),
        },
        {
            "id": "source-document:appendix",
            "model": "source_document",
            "payload": {
                "title": resources["appendix"].name,
                "media_type": "application/pdf",
            },
            "source_refs": ("appendix",),
        },
    )


ROOT = Path(__file__).parent""",
    )
    domain_source = domain_source.replace(
        'models={"project": Project},',
        'models={"project": Project, "source_document": SourceDocument},\n'
        '    connectors={"mixed_resources": extract_dataset},',
    )
    domain_path.write_text(domain_source, encoding="utf-8")

    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["records"] = {}
    manifest["datasets"] = {
        "feasibility-inputs": {
            "sources": {
                source_id: f"data/{name}"
                for source_id, (name, _) in sources.items()
            }
        }
    }
    manifest["connectors"] = {
        "extract-feasibility-inputs": {
            "dataset": "feasibility-inputs",
            "handler": "mixed_resources",
        }
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    result = build(project)

    dataset = result.project.datasets["feasibility-inputs"]
    assert {source.media_type for source in dataset.sources} == {
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "text/csv",
    }
    run = result.project.connector_runs["extract-feasibility-inputs"]
    assert run.record_ids == ("project", "source-document:appendix")
    assert run.output_fingerprint.startswith("sha256:")
    assert set(result.project.records) == {"project", "source-document:appendix"}
    assert result.instances["source-document:appendix"].title == "appendix.pdf"
    assert dict(result.instances["project"].source_fingerprints).keys() == {
        "appendix",
        "brief",
        "prices",
        "slides",
    }


def test_connector_scope_does_not_hide_uncovered_dataset_sources(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    (project / "data" / "brief.txt").write_text("brief", encoding="utf-8")
    (project / "data" / "appendix.txt").write_text(
        "appendix",
        encoding="utf-8",
    )
    domain_path = project / "domain.py"
    domain_source = domain_path.read_text(encoding="utf-8")
    domain_source = domain_source.replace(
        "\n\nROOT = Path(__file__).parent",
        """

def extract_brief(resources):
    assert set(resources) == {"brief"}
    return ({
        "id": "project",
        "model": "project",
        "payload": {
            "name": "单来源连接器",
            "budget": 80,
            "approved_budget": 100,
            "owner": "示例团队",
        },
        "source_refs": ("brief",),
    },)


ROOT = Path(__file__).parent""",
    )
    domain_source = domain_source.replace(
        'models={"project": Project},',
        'models={"project": Project},\n'
        '    connectors={"brief": extract_brief},',
    )
    domain_path.write_text(domain_source, encoding="utf-8")

    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["records"] = {}
    manifest["datasets"] = {
        "inputs": {
            "sources": {
                "brief": "data/brief.txt",
                "appendix": "data/appendix.txt",
            }
        }
    }
    manifest["connectors"] = {
        "extract-brief": {
            "dataset": "inputs",
            "handler": "brief",
            "sources": ["brief"],
        }
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    runner = ConnectorRunner(project).run(["extract-brief"])
    assert tuple(runner.connector_runs) == ("extract-brief",)
    assert runner.instances["project"].name == "单来源连接器"
    assert any(
        item.code == "QG-INGESTION-COVERAGE"
        for item in runner.ingestion_diagnostics
    )

    with pytest.raises(
        IngestionError,
        match="QG-INGESTION-COVERAGE",
    ) as raised:
        build(project)

    partial = raised.value.partial_project
    run = partial.connector_runs["extract-brief"]
    assert run.status == "extracted"
    assert dict(run.source_fingerprints).keys() == {"brief"}
    assert partial.instances["project"].name == "单来源连接器"
    assert any(
        item.subject == "inputs/appendix"
        for item in partial.ingestion_diagnostics
    )


def test_block_tree_infers_parametric_and_preserves_manual_fixed_literals(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    tree = project / "templates" / "report.blocks.yaml"
    write_yaml(
        tree,
        {
            "schema_version": "1",
            "blocks": [
                {
                    "id": "title",
                    "parent_id": "document",
                    "kind": "heading",
                    "mode": "auto",
                    "content": "[[project.name]]",
                },
                {
                    "id": "literal",
                    "parent_id": "title",
                    "kind": "paragraph",
                    "mode": "fixed",
                    "content": "project.name",
                },
                {
                    "id": "wiki-value",
                    "parent_id": "title",
                    "kind": "paragraph",
                    "mode": "auto",
                    "content": "项目名称：[[project.name]]",
                },
                {
                    "id": "maturity",
                    "parent_id": "title",
                    "kind": "paragraph",
                    "mode": "fixed",
                    "content": (
                        "从[[L1 -> 运营商内部系统成熟度.L1]]到"
                        "[[运营商内部系统成熟度.L3|L3]]，"
                        "本项目采用[[L3 -> 运营商内部系统成熟度.L3]]。"
                    ),
                },
            ],
        },
    )
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["drafts"]["document"]["source"] = "report.blocks.yaml"
    write_yaml(project / "atomdocs.yaml", manifest)

    result = build(project)

    definitions = {
        item.id: item for item in result.template.graph.nodes
    }
    assert definitions["title"].realization_mode == "parametric"
    assert definitions["title"].mode_source == "inferred"
    assert definitions["literal"].realization_mode == "fixed"
    assert definitions["literal"].literal
    assert result.content.block("title").text == "本地优先文档工程示例"
    assert result.content.block("literal").text == "project.name"
    assert result.content.block("literal").parent_id == "title"
    assert definitions["wiki-value"].realization_mode == "parametric"
    assert result.content.block("wiki-value").text == (
        "项目名称：本地优先文档工程示例"
    )
    assert [
        (reference.kind, reference.text, reference.target)
        for reference in result.content.block("wiki-value").references
    ] == [("wiki", "本地优先文档工程示例", "project.name")]
    assert [
        (reference.kind, reference.text, reference.target)
        for reference in result.content.block("maturity").references
    ] == [
        ("reverse-wiki", "L1", "运营商内部系统成熟度.L1"),
        ("wiki", "L3", "运营商内部系统成熟度.L3"),
        ("reverse-wiki", "L3", "运营商内部系统成熟度.L3"),
    ]


def test_virtual_source_streams_parseable_resources_without_dumping(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    domain_path = project / "domain.py"
    source = domain_path.read_text(encoding="utf-8")
    source = source.replace(
        "from atomdocs import DomainPlugin",
        """from atomdocs import (
    DomainPlugin,
    ParseableResource,
    SourceMetadata,
    StaticSourceReader,
)""",
    )
    source = source.replace(
        "\n\nROOT = Path(__file__).parent",
        """

def open_project_api(request):
    metadata = SourceMetadata(
        id=request.id,
        uri=request.uri,
        media_type=request.media_type,
        capabilities=request.capabilities,
        fingerprint="sha256:api-snapshot-v7",
        version=request.version,
        volatile=request.volatile,
        provider=request.provider,
        parameters=request.parameters,
    )
    resource = ParseableResource.create(
        id="project-api:PRJ-1",
        source_id=request.id,
        media_type="application/json",
        kind="record",
        value={
            "name": "虚拟来源项目",
            "budget": 80,
            "approved_budget": 100,
            "owner": "API 团队",
        },
        locator="projects/PRJ-1",
        version=request.version,
    )
    return StaticSourceReader(metadata, (resource,))


def extract_project_api(sources):
    assert sources.source("project-api").path is None
    resource, = tuple(sources.resources("project-api"))
    return ({
        "id": "project",
        "model": "project",
        "payload": dict(resource.value),
        "source_refs": ("project-api",),
        "source_locators": (resource.locator,),
    },)


ROOT = Path(__file__).parent""",
    )
    source = source.replace(
        "models={\"project\": Project},",
        """models={"project": Project},
    connectors={"project_api": extract_project_api},
    source_adapters={"memory_api": open_project_api},""",
    )
    domain_path.write_text(source, encoding="utf-8")
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["records"] = {}
    manifest["datasets"] = {
        "project-system": {
            "sources": {
                "project-api": {
                    "kind": "virtual",
                    "adapter": "memory_api",
                    "uri": "api://projects/PRJ-1",
                    "media_type": "application/json",
                    "capabilities": [
                        "metadata",
                        "stream",
                        "query",
                        "snapshot",
                    ],
                    "parameters": {
                        "project_id": "PRJ-1",
                        "fields": ["name", "budget", "owner"],
                    },
                    "version": "snapshot-v7",
                    "provider": "project-system",
                }
            }
        }
    }
    manifest["connectors"] = {
        "extract-project-api": {
            "dataset": "project-system",
            "handler": "project_api",
        }
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    result = build(project)

    source = result.project.datasets["project-system"].source("project-api")
    assert source.path is None
    assert source.uri == "api://projects/PRJ-1"
    assert source.capabilities == {
        "metadata",
        "stream",
        "query",
        "snapshot",
    }
    run = result.project.connector_runs["extract-project-api"]
    assert run.status == "extracted"
    assert run.record_ids == ("project",)
    assert result.project.record_sequences[run.id].fingerprint == (
        run.output_fingerprint
    )
    assert result.instances["project"].owner == "API 团队"
    assert result.quality.gate("QG-INGESTION-SOURCE", "project-api").passed


def test_virtual_source_rejects_manifest_credentials_and_unversioned_state(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["records"] = {}
    manifest["datasets"] = {
        "unsafe": {
            "sources": {
                "api": {
                    "kind": "virtual",
                    "adapter": "missing",
                    "uri": "api://unsafe",
                    "parameters": {"api_token": "must-not-be-here"},
                }
            }
        }
    }
    manifest["connectors"] = {
        "unsafe": {"dataset": "unsafe", "handler": "missing"}
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    with pytest.raises(
        Exception,
        match="version or set volatile|credentials must not enter manifest",
    ):
        build(project)


def test_connector_failure_preserves_valid_partial_json_sequence(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    domain_path = project / "domain.py"
    source = domain_path.read_text(encoding="utf-8")
    source = source.replace(
        "\n\nROOT = Path(__file__).parent",
        """

def extract_partial(sources):
    return (
        {
            "id": "project",
            "model": "project",
            "payload": {
                "name": "部分提取项目",
                "budget": 80,
                "approved_budget": 100,
                "owner": "接入团队",
            },
            "source_refs": ("brief",),
        },
        {
            "id": "broken-envelope",
            "model": "project",
            "payload": "not-an-object",
            "source_refs": ("brief",),
        },
    )


ROOT = Path(__file__).parent""",
    )
    source = source.replace(
        'models={"project": Project},',
        'models={"project": Project},\n'
        '    connectors={"partial": extract_partial},',
    )
    domain_path.write_text(source, encoding="utf-8")
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["records"] = {}
    manifest["datasets"] = {
        "inputs": {"sources": {"brief": "data/project.yaml"}}
    }
    manifest["connectors"] = {
        "extract-inputs": {"dataset": "inputs", "handler": "partial"}
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    with pytest.raises(IngestionError) as captured:
        build(project)

    partial = captured.value.partial_project
    run = partial.connector_runs["extract-inputs"]
    assert run.status == "partial"
    assert run.record_ids == ("project",)
    assert partial.instances["project"].owner == "接入团队"
    assert partial.record_sequences["extract-inputs"].records[0].id == "project"
    assert partial.ingestion_diagnostics[0].phase == "envelope"
    assert partial.ingestion_diagnostics[0].record_id == "broken-envelope"


def test_model_validator_failure_preserves_rejected_data_diagnostic(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    record = load_yaml(project / "data/project.yaml")
    record["budget"] = 120
    record["approved_budget"] = 100
    write_yaml(project / "data/project.yaml", record)

    with pytest.raises(RecordError) as captured:
        build(project)

    partial = captured.value.partial_project
    assert partial.records["project"].payload["budget"] == 120
    assert "project" not in partial.instances
    diagnostic, = partial.data_diagnostics
    assert diagnostic.phase == "deserialize-validate"
    assert diagnostic.model_id == "project"
    assert "budget must not exceed approved_budget" in diagnostic.message
    payload = diagnostic.as_dict()
    assert payload["rule"]["kind"] == "schema-field-model-validator"
    assert payload["rule"]["title"] == "Record 必须满足 Class Schema 与 Validator"
    assert payload["verdict"] == "fail"
    assert "budget must not exceed approved_budget" in (
        payload["observations"][0]["expected"]
    )
    assert payload["trace"][0]["kind"] == "validation"
    assert payload["evidence_refs"][0]["location"]["resource"]["kind"] == "source"


def test_object_graph_projects_explicit_typed_references(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    domain_path = project / "domain.py"
    source = domain_path.read_text(encoding="utf-8")
    source = source.replace(
        "class Project(BaseModel):",
        """class RelatedProject(BaseModel):
    name: str


class Project(BaseModel):""",
    )
    source = source.replace(
        "    owner: str = Field(min_length=1)",
        """    owner: str = Field(min_length=1)
    related_project: str = Field(
        json_schema_extra={
            "atomdocs_relation": "reference",
                "atomdocs_target_class": "related_project",
        }
    )""",
    )
    source = source.replace(
        'models={"project": Project},',
        'models={"project": Project, "related_project": RelatedProject},',
    )
    domain_path.write_text(source, encoding="utf-8")
    record = load_yaml(project / "data/project.yaml")
    record["related_project"] = "related"
    write_yaml(project / "data/project.yaml", record)
    write_yaml(project / "data/related.yaml", {"name": "关联项目"})
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["records"]["related"] = {
        "file": "data/related.yaml",
        "class_id": "related_project",
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    result = build(project)

    relation, = result.project.object_graph.relations
    assert relation.source_object_id == "project"
    assert relation.field_id == "related_project"
    assert relation.target_object_id == "related"
    assert result.project.object_graph.outgoing("project") == (relation,)
    assert result.quality.gate("QG-DATA-OBJECT-GRAPH").passed


def test_instance_graph_rejects_missing_reference(tmp_path: Path) -> None:
    project = project_copy(tmp_path)
    domain_path = project / "domain.py"
    source = domain_path.read_text(encoding="utf-8").replace(
        "    owner: str = Field(min_length=1)",
        """    owner: str = Field(min_length=1)
    related_project: str = Field(
        json_schema_extra={"atomdocs_relation": "reference"}
    )""",
    )
    domain_path.write_text(source, encoding="utf-8")
    record = load_yaml(project / "data/project.yaml")
    record["related_project"] = "missing"
    write_yaml(project / "data/project.yaml", record)

    with pytest.raises(RecordError, match="QG-DATA-REFERENCE"):
        build(project)


def test_explicit_parametric_collections_realize_from_structured_references(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    tree_path = project / "drafts" / "document" / "content.blocks.yaml"
    write_yaml(
        tree_path,
        {
            "schema_version": "1",
            "template_id": "structured-report",
            "blocks": [
                {
                    "id": "title",
                    "kind": "heading",
                    "mode": "parametric",
                    "content": "[[project.name]]",
                },
                {
                    "id": "metrics",
                    "parent_id": "title",
                    "kind": "table",
                    "role": "metric-table",
                    "mode": "parametric",
                    "content": (
                        "指标|数值\n"
                        "预算|[[project.budget_display]]\n"
                        "负责人|[[project.owner]]"
                    ),
                },
                {
                    "id": "actions",
                    "parent_id": "title",
                    "kind": "unordered_list",
                    "role": "action-list",
                    "mode": "parametric",
                    "content": (
                        "核对预算 [[project.budget_display]]\n"
                        "联系[[project.owner]]"
                    ),
                },
                {
                    "id": "constant-note",
                    "parent_id": "title",
                    "kind": "paragraph",
                    "role": "paragraph",
                    "mode": "fixed",
                    "content": "固定说明",
                },
            ],
        },
    )
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["drafts"]["document"]["source"] = (
        "drafts/document/content.blocks.yaml"
    )
    write_yaml(project / "atomdocs.yaml", manifest)

    result = build(project)

    definition = result.template.graph.node("metrics")
    assert definition.realization_mode == "parametric"
    assert definition.kind == "table"
    assert result.content.block("metrics").rows == (
        ("指标", "数值"),
        ("预算", "80.00"),
        ("负责人", "示例团队"),
    )
    assert result.content.block("actions").items == (
        "核对预算 80.00",
        "联系示例团队",
    )
    rendered = result.artifacts["markdown"].path.read_text(encoding="utf-8")
    assert "| 预算 | 80.00 |" in rendered
    assert "- 联系示例团队" in rendered

    write_yaml(tree_path, template_tree_document(result.template))

    migrated = build(project)

    assert migrated.content.block("metrics").rows == result.content.block(
        "metrics"
    ).rows
    assert migrated.content.block("actions").items == result.content.block(
        "actions"
    ).items
    migrated_document = load_yaml(tree_path)
    metrics = next(
        item for item in migrated_document["blocks"] if item["id"] == "metrics"
    )
    assert metrics["content"].startswith("指标|数值")
    constant = next(
        item
        for item in migrated_document["blocks"]
        if item["id"] == "constant-note"
    )
    assert constant["content"] == "固定说明"
    assert constant["mode"] == "fixed"


def test_generated_table_rejects_inconsistent_rows(tmp_path: Path) -> None:
    project = project_copy(tmp_path)
    tree_path = project / "drafts" / "document" / "content.blocks.yaml"
    write_yaml(
        tree_path,
        {
            "schema_version": "1",
            "blocks": [
                {
                    "id": "bad",
                    "kind": "table",
                    "mode": "fixed",
                    "content": "指标|数值\n预算",
                }
            ],
        },
    )
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["drafts"]["document"]["source"] = (
        "drafts/document/content.blocks.yaml"
    )
    write_yaml(project / "atomdocs.yaml", manifest)

    with pytest.raises(ContentError, match="inconsistent row widths"):
        build(project)


def test_reportable_policy_diagnostic_is_exposed_as_structured_evidence(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    (project / "policies" / "test_reportable.py").write_text(
        """import pytest

@pytest.mark.atomdocs_policy(
    id="OPS-MARGIN",
    title="经营预算应低于预警阈值",
    explanation="比较项目预算与经营预警阈值。",
    severity="warning",
    disposition="report",
    subject="project",
    translations={
        "en": {
            "title": "Operating budget should remain below the warning threshold",
            "explanation": "Compare the project budget with the warning threshold.",
        },
    },
)
def test_margin_warning(instances, record_property):
    record_property(
        "atomdocs_message_translations",
        {"en": "The budget exceeds the operating warning threshold."},
    )
    assert instances["project"].budget < 50, "预算高于经营预警阈值"
""",
        encoding="utf-8",
    )
    result = build(project)

    diagnostic = next(
        item for item in result.policy.diagnostics if item.rule_id == "OPS-MARGIN"
    )
    assert not diagnostic.passed
    assert diagnostic.disposition == "report"
    assert diagnostic.severity == "warning"
    assert "预算高于经营预警阈值" in diagnostic.message
    assert diagnostic.id.startswith("diagnostic:OPS-MARGIN:")
    assert diagnostic.as_dict()["assertion_id"] == "OPS-MARGIN"
    assert diagnostic.as_dict()["translations"]["en"] == {
        "message": "The budget exceeds the operating warning threshold.",
        "rule_explanation": "Compare the project budget with the warning threshold.",
        "rule_title": "Operating budget should remain below the warning threshold",
    }
    assert result.bundle is not None
    diagnostics = json.loads(
        result.bundle.diagnostics_path.read_text(encoding="utf-8")
    )
    assert any(
        item["rule_id"] == "OPS-MARGIN"
        for item in diagnostics["policy"]
    )


def test_missing_instance_binding_is_a_content_quality_gate(tmp_path: Path) -> None:
    project = project_copy(tmp_path)
    template_path = active_content_source(project)
    template_path.write_text(
        "<!-- atomdocs: id=title -->\n# [[unknown.name]]\n",
        encoding="utf-8",
    )

    with pytest.raises(ContentError, match="QG-CONTENT-SLOTS"):
        build(project)


def test_block_graph_identity_and_structure_are_quality_gates(tmp_path: Path) -> None:
    project = project_copy(tmp_path)
    template_path = active_content_source(project)
    template_path.write_text(
        "<!-- atomdocs: id=body -->\nfirst\n\n"
        "<!-- atomdocs: id=body -->\nsecond\n",
        encoding="utf-8",
    )

    with pytest.raises(ContentError, match="QG-CONTENT-GRAPH"):
        build(project)


def test_markdown_adapter_rejects_unsupported_interpolation_syntax(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    template_path = active_content_source(project)
    template_path.write_text(
        "{% for item in project.items %}\n- {{ item }}\n{% endfor %}\n",
        encoding="utf-8",
    )

    with pytest.raises(ContentError, match="unsupported interpolation syntax"):
        build(project)


def test_artifact_output_cannot_escape_local_project(tmp_path: Path) -> None:
    project = project_copy(tmp_path)
    manifest_path = project / "atomdocs.yaml"
    manifest = load_yaml(manifest_path)
    manifest["presentations"]["markdown"]["output"] = "../escaped.md"
    write_yaml(manifest_path, manifest)

    with pytest.raises(PresentationError, match="escapes project"):
        build(project)

    assert not (tmp_path / "escaped.md").exists()


def test_content_fingerprint_is_stable_across_project_locations(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    ignored = shutil.ignore_patterns(
        "output", ".atomdocs", ".pytest_cache", "__pycache__"
    )
    shutil.copytree(EXAMPLE, first, ignore=ignored)
    shutil.copytree(EXAMPLE, second, ignore=ignored)

    first_result = build(first)
    second_result = build(second)

    assert first_result.content.fingerprint == second_result.content.fingerprint
    assert (
        first_result.content.resource("resource:architecture").fingerprint
        == second_result.content.resource("resource:architecture").fingerprint
    )
    assert (
        first_result.instances["project"].fingerprint
        == second_result.instances["project"].fingerprint
    )


def test_renderer_capability_mismatch_is_a_presentation_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = project_copy(tmp_path)
    manifest_path = project / "atomdocs.yaml"
    manifest = load_yaml(manifest_path)
    manifest["presentations"]["markdown"]["renderer"] = (
        "atomdocs_test_limited_renderer:renderer"
    )
    write_yaml(manifest_path, manifest)
    renderer = types.SimpleNamespace(
        name="limited",
        version="1",
        target_formats=frozenset({"markdown"}),
        capabilities=frozenset({"document", "heading", "paragraph"}),
        render=lambda request: pytest.fail("capability Gate must run before Renderer"),
    )
    module = types.ModuleType("atomdocs_test_limited_renderer")
    module.renderer = renderer
    monkeypatch.setitem(sys.modules, module.__name__, module)

    with pytest.raises(PresentationError, match="QG-PRESENTATION-CAPABILITY"):
        build(project)

    assert not (project / "output" / "report.md").exists()


def test_invalid_target_document_is_a_presentation_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = project_copy(tmp_path)
    manifest_path = project / "atomdocs.yaml"
    manifest = load_yaml(manifest_path)
    manifest["presentations"]["markdown"]["renderer"] = (
        "atomdocs_test_invalid_renderer:renderer"
    )
    write_yaml(manifest_path, manifest)
    renderer = types.SimpleNamespace(
        name="invalid",
        version="1",
        target_formats=frozenset({"markdown"}),
        capabilities=frozenset(
            {"document", "heading", "paragraph", "list", "table", "media"}
        ),
        render=lambda request: TargetDocument(
            "markdown",
            "commonmark",
            b"invalid",
            "sha256:not-the-payload",
        ),
    )
    module = types.ModuleType("atomdocs_test_invalid_renderer")
    module.renderer = renderer
    monkeypatch.setitem(sys.modules, module.__name__, module)

    with pytest.raises(PresentationError, match="QG-PRESENTATION-TARGET"):
        build(project)

    assert not (project / "output" / "report.md").exists()


def test_renderer_must_preserve_target_lowering_fingerprint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = project_copy(tmp_path)
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["presentations"]["markdown"]["renderer"] = (
        "atomdocs_test_unlowered_renderer:renderer"
    )
    write_yaml(project / "atomdocs.yaml", manifest)
    from atomdocs import target_document

    renderer = types.SimpleNamespace(
        name="unlowered",
        version="1",
        target_formats=frozenset({"markdown"}),
        capabilities=frozenset(
            {"document", "heading", "paragraph", "list", "table", "media"}
        ),
        render=lambda request: target_document(
            "markdown",
            "commonmark",
            b"valid target without lowering",
        ),
    )
    module = types.ModuleType("atomdocs_test_unlowered_renderer")
    module.renderer = renderer
    monkeypatch.setitem(sys.modules, module.__name__, module)

    with pytest.raises(PresentationError, match="QG-PRESENTATION-LOWERING"):
        build(project)


def test_validate_renders_targets_without_writing_or_replacing_artifacts(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    output = project / "output" / "report.md"
    output.parent.mkdir()
    output.write_text("existing artifact\n", encoding="utf-8")

    result = validate(project)

    assert result.quality.passed
    assert result.artifacts == {}
    assert result.targets["markdown"].target_format == "markdown"
    assert result.targets["markdown"].fingerprint.startswith("sha256:")
    assert output.read_text(encoding="utf-8") == "existing artifact\n"


def test_expected_failures_expose_machine_readable_diagnostics(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    record_path = project / "data" / "project.yaml"
    record = load_yaml(record_path)
    record["budget"] = 120
    write_yaml(record_path, record)

    with pytest.raises(RecordError) as failure:
        validate(project)

    diagnostic = failure.value.diagnostic
    assert diagnostic.code == "QG-DATA-CLASS"
    assert diagnostic.layer == "data"
    assert diagnostic.category == "RecordError"
    assert diagnostic.message.startswith("record 'project' does not satisfy")
    payload = diagnostic.as_dict()
    assert payload["schema_version"] == "2"
    assert payload["severity"] == "error"
    assert payload["producer"] == "atomdocs"
    assert payload["location"]["resource"] == {
        "kind": "project",
        "id": "project",
        "path": None,
        "uri": None,
        "version": None,
    }
    assert payload["id"].startswith("QG-DATA-CLASS:")
    assert payload["fingerprint"].startswith("sha256:")


def test_generated_block_uses_closed_scope_and_records_evidence(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    domain_path = project / "domain.py"
    source = domain_path.read_text(encoding="utf-8")
    source = source.replace(
        "\nplugin = DomainPlugin(",
        """

def generate_summary(request):
    project = request.inputs["slot:project"]
    return {
        "value": f"{project['name']}由{project['owner']}负责。",
        "evidence": [{
            "output": "value",
            "object_id": "slot:project",
            "field_id": "owner",
            "rationale": "项目名称与责任团队来自已绑定 Project Instance。",
        }],
    }


plugin = DomainPlugin(""",
    )
    source = source.replace(
        'models={"project": Project},',
        'models={"project": Project},\n'
        '    generators={"summary": generate_summary},',
    )
    domain_path.write_text(source, encoding="utf-8")
    tree = {
        "schema_version": "1",
        "template_id": "generated-report",
        "blocks": [
            {
                "id": "title",
                "parent_id": "document",
                "kind": "heading",
                "role": "document-title",
                "mode": "parametric",
                "content": "[[project.name]]",
            },
            {
                "id": "summary",
                "parent_id": "title",
                "kind": "paragraph",
                "role": "executive-summary",
                "mode": "generated",
                "content": "",
                "generation": {
                    "generator": "project-summary",
                    "instruction": "根据 Project 对象撰写一句可追溯摘要。",
                    "scope": {"slots": ["project"]},
                    "traceability": "required",
                },
            },
        ],
    }
    write_yaml(project / "templates" / "report.blocks.yaml", tree)
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["drafts"]["document"]["source"] = "report.blocks.yaml"
    manifest["generators"] = {
        "project-summary": {
            "handler": "summary",
            "version": "2026-07-24",
            "parameters": {"temperature": 0},
        }
    }
    manifest["channels"] = {
        "web": {
            "version": "1",
            "presentations": ["markdown"],
            "default": "markdown",
            "constraints": {"delivery": "browser"},
        }
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    result = build(project)

    assert result.content.block("summary").text.endswith("由示例团队负责。")
    generation = result.content.generation_results[0]
    assert generation.scope.slot_ids == ("project",)
    assert generation.evidence[0].object_id == "slot:project"
    assert generation.review_status == "not-required"
    assert result.quality.gate("QG-CONTENT-GENERATION", "summary").passed
    assert result.channels["web"].default_presentation_id == "markdown"
    assert result.quality.gate("QG-PRESENTATION-CHANNEL", "web").passed
    assert result.project.asset_index.asset(
        "asset://generation-spec/document/summary"
    ).depends_on == (
        "asset://content-draft/document",
        "asset://generator/project-summary",
    )
    assert result.project.asset_index.asset(
        "asset://target-channel/web"
    ).used_by == ()
    assert result.bundle is not None
    provenance = json.loads(
        result.bundle.provenance_path.read_text(encoding="utf-8")
    )
    assert provenance["content"]["generation_results"][0][
        "scope_fingerprint"
    ] == generation.scope.fingerprint
    assert provenance["channels"][0]["artifact_fingerprints"]["markdown"]


def test_model_generated_block_requires_explicit_candidate_acceptance(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    tree = {
        "schema_version": "1",
        "template_id": "model-generated-report",
        "blocks": [
            {
                "id": "title",
                "parent_id": "document",
                "kind": "heading",
                "mode": "parametric",
                "content": "[[project.name]]",
            },
            {
                "id": "summary",
                "parent_id": "title",
                "kind": "paragraph",
                "mode": "generated",
                "content": "",
                "generation": {
                    "generator": "guided-summary",
                    "instruction": "根据 Project 对象形成一句摘要。",
                    "scope": {"slots": ["project"]},
                    "traceability": "required",
                    "review": "required",
                },
            },
        ],
    }
    source_path = project / "templates" / "report.blocks.yaml"
    write_yaml(source_path, tree)
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["drafts"]["document"]["source"] = "report.blocks.yaml"
    manifest["generators"] = {
        "guided-summary": {
            "kind": "model",
            "provider": "local-model",
            "model": "test-model",
            "version": "prompt-v1",
            "parameters": {"temperature": 0},
        }
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    with pytest.raises(ContentError, match="explicitly accepted_result"):
        build(project, write_artifacts=False)

    prepared = prepare_generation(
        project,
        draft_id="document",
        block_id="summary",
    )
    assert prepared.request.generator_kind == "model"
    assert prepared.request.provider_id == "local-model"
    candidate = create_generation_candidate(
        declaration=prepared.declaration,
        request=prepared.request,
        provider_id="local-model",
        model="test-model",
        raw={
            "value": "示例项目由示例团队负责。",
            "evidence": [
                {
                    "output": "value",
                    "object_id": "slot:project",
                    "field_id": "owner",
                    "rationale": "摘要来自闭合的 Project Slot。",
                }
            ],
        },
        response_id="response-1",
        usage={"input_tokens": 12, "output_tokens": 8, "total_tokens": 20},
    )
    tree["blocks"][1]["generation"]["accepted_result"] = asdict(
        candidate.accepted_source()
    )
    write_yaml(source_path, tree)

    result = build(project, write_artifacts=False)

    assert result.content.block("summary").text == "示例项目由示例团队负责。"
    generation = result.content.generation_results[0]
    assert generation.generator_kind == "model"
    assert generation.provider_id == "local-model"
    assert generation.model == "test-model"
    assert generation.review_status == "accepted"
    assert generation.request_fingerprint == prepared.request.fingerprint

    tree["blocks"][1]["generation"]["instruction"] = "改写为两句摘要。"
    write_yaml(source_path, tree)
    with pytest.raises(ContentError, match="is stale"):
        build(project, write_artifacts=False)


def test_explicit_object_slot_binding_uses_object_fingerprint(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["slots"] = {
        "project": {
            "provider": "project",
            "value_kind": "object",
            "class_id": "project",
        }
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    result = build(project, write_artifacts=False)

    binding = result.content.slot("project")
    assert binding.provider_id == "project"
    assert binding.provider_kind == "object"
    assert binding.provider_fingerprint == result.objects["project"].fingerprint


def test_property_slot_enters_generation_scope_with_property_fingerprint(
    tmp_path: Path,
) -> None:
    project = project_copy(tmp_path)
    domain_path = project / "domain.py"
    source = domain_path.read_text(encoding="utf-8")
    source = source.replace(
        "\nplugin = DomainPlugin(",
        """

def generate_owner(request):
    return {
        "value": f"责任单位为{request.inputs['slot:owner']}。",
        "evidence": [{
            "output": "value",
            "object_id": "slot:owner",
            "field_id": "owner",
            "rationale": "责任单位来自显式 Property Slot。",
        }],
    }


plugin = DomainPlugin(""",
    )
    source = source.replace(
        'models={"project": Project},',
        'models={"project": Project},\n'
        '    generators={"owner": generate_owner},',
    )
    domain_path.write_text(source, encoding="utf-8")
    write_yaml(
        project / "templates" / "report.blocks.yaml",
        {
            "schema_version": "1",
            "blocks": [
                {
                    "id": "title",
                    "kind": "heading",
                    "mode": "parametric",
                    "content": "[[project.name]]",
                },
                {
                    "id": "summary",
                    "parent_id": "title",
                    "kind": "paragraph",
                    "mode": "generated",
                    "content": "",
                    "generation": {
                        "generator": "owner",
                        "instruction": "写明责任单位。",
                        "scope": {"slots": ["owner"]},
                    },
                }
            ],
        },
    )
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["drafts"]["document"]["source"] = "report.blocks.yaml"
    manifest["content"]["slots"] = {
        "project": {
            "provider": "project",
            "value_kind": "object",
            "class_id": "project",
        },
        "owner": {
            "provider": "project",
            "value_kind": "scalar",
            "property_id": "owner",
        }
    }
    manifest["generators"] = {
        "owner": {
            "handler": "owner",
            "version": "1",
            "parameters": {},
        }
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    result = build(project, write_artifacts=False)

    property_ = result.objects["project"].property("owner")
    generation_input = result.content.generation_results[0].scope.inputs[0]
    assert generation_input.id == "slot:owner"
    assert generation_input.kind == "scalar"
    assert generation_input.value == "示例团队"
    assert generation_input.fingerprint == property_.fingerprint
    assert generation_input.source_ids == tuple(
        source_id for source_id, _ in property_.source_fingerprints
    )


def test_generated_block_rejects_evidence_outside_scope(tmp_path: Path) -> None:
    project = project_copy(tmp_path)
    domain_path = project / "domain.py"
    source = domain_path.read_text(encoding="utf-8")
    source = source.replace(
        "\nplugin = DomainPlugin(",
        """

def generate_summary(request):
    return {
        "value": "越权生成",
        "evidence": [{
            "output": "value",
            "object_id": "slot:not-allowed",
            "rationale": "非法证据。",
        }],
    }


plugin = DomainPlugin(""",
    )
    source = source.replace(
        'models={"project": Project},',
        'models={"project": Project},\n'
        '    generators={"summary": generate_summary},',
    )
    domain_path.write_text(source, encoding="utf-8")
    write_yaml(
        project / "templates" / "report.blocks.yaml",
        {
            "schema_version": "1",
            "blocks": [
                {
                    "id": "title",
                    "kind": "heading",
                    "mode": "parametric",
                    "content": "[[project.name]]",
                },
                {
                    "id": "summary",
                    "parent_id": "title",
                    "kind": "paragraph",
                    "mode": "generated",
                    "generation": {
                        "generator": "summary",
                        "instruction": "生成摘要",
                        "scope": {"slots": ["project"]},
                    },
                }
            ],
        },
    )
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["content"]["drafts"]["document"]["source"] = "report.blocks.yaml"
    manifest["generators"] = {
        "summary": {"handler": "summary", "version": "1"}
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    with pytest.raises(ContentError, match="outside Scope"):
        build(project)


def test_channel_rejects_unknown_profile(tmp_path: Path) -> None:
    project = project_copy(tmp_path)
    manifest = load_yaml(project / "atomdocs.yaml")
    manifest["channels"] = {
        "print": {"presentations": ["missing"], "default": "missing"}
    }
    write_yaml(project / "atomdocs.yaml", manifest)

    with pytest.raises(ProjectError, match="unknown presentation profiles"):
        build(project)
