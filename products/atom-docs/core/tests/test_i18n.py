from pathlib import Path

from pydantic import BaseModel, computed_field
import pytest

from atomdocs import (
    DomainPlugin,
    ProjectError,
    ProjectManifest,
)
from atomdocs.data import describe_model
from atomdocs.i18n import load_project_translations


class Project(BaseModel):
    name: str

    @computed_field
    @property
    def display_name(self) -> str:
        return self.name


def metadata_manifest(**metadata):
    return ProjectManifest.model_validate(
        {
            "domain": "domain.py:plugin",
            "metadata": metadata,
            "records": {"project": "project.json"},
            "content": {
                "entry_draft": "document",
                "drafts": {
                    "document": {
                        "title": "Report",
                        "source": "drafts/document/content.blocks.yaml",
                    }
                },
            },
                "presentations": {
                    "markdown": {
                        "target_format": "markdown",
                        "output": "dist/report.md",
                        "style_architecture": "markdown",
                    }
                },
                "style_architectures": {
                    "markdown": {
                        "target_format": "markdown",
                        "registered_styles": "presentation/markdown.styles.yaml",
                        "bindings": "presentation/markdown.bindings.yaml",
                    }
                },
        }
    )


def write_i18n(root: Path, content: str) -> Path:
    path = root / "i18n" / "zh-CN.yaml"
    path.parent.mkdir()
    path.write_text(content, encoding="utf-8")
    return path


def plugin() -> DomainPlugin:
    return DomainPlugin(id="test", models={"project": Project}).validate()


def test_working_language_and_i18n_file_are_configured_together() -> None:
    with pytest.raises(
        ValueError,
        match="metadata.working_language and metadata.i18n",
    ):
        metadata_manifest(working_language="zh-CN")

    manifest = metadata_manifest(
        working_language=" zh-CN ",
        i18n="i18n/zh-CN.yaml",
    )
    assert manifest.metadata.working_language == "zh-CN"
    assert manifest.metadata.i18n == Path("i18n/zh-CN.yaml")


def test_i18n_requires_complete_input_and_computed_field_coverage(
    tmp_path: Path,
) -> None:
    write_i18n(
        tmp_path,
        """
language: zh-CN
models:
  project:
    label: 项目
    fields:
      name: 名称
""",
    )
    manifest = metadata_manifest(
        working_language="zh-CN",
        i18n="i18n/zh-CN.yaml",
    )

    with pytest.raises(
        ProjectError,
        match="does not translate Fields.*display_name",
    ):
        load_project_translations(tmp_path, manifest.metadata, plugin())


def test_i18n_rejects_stale_models_and_fields(tmp_path: Path) -> None:
    write_i18n(
        tmp_path,
        """
language: zh-CN
models:
  project:
    label: 项目
    fields:
      name: 名称
      display_name: 显示名称
      removed: 已删除字段
""",
    )
    manifest = metadata_manifest(
        working_language="zh-CN",
        i18n="i18n/zh-CN.yaml",
    )

    with pytest.raises(
        ProjectError,
        match="translates unknown Fields.*removed",
    ):
        load_project_translations(tmp_path, manifest.metadata, plugin())


def test_i18n_labels_are_projected_into_data_contract(tmp_path: Path) -> None:
    write_i18n(
        tmp_path,
        """
language: zh-CN
models:
  project:
    label: 项目
    fields:
      name: 名称
      display_name: 显示名称
""",
    )
    manifest = metadata_manifest(
        working_language="zh-CN",
        i18n="i18n/zh-CN.yaml",
    )
    translations = load_project_translations(
        tmp_path,
        manifest.metadata,
        plugin(),
    )
    assert translations is not None

    model = describe_model(
        "project",
        Project,
        label=translations.model_label("project"),
        field_labels=translations.models["project"].fields,
    )

    assert model.label == "项目"
    assert model.field("name").label == "名称"
    assert model.field("display_name").label == "显示名称"


def test_i18n_language_must_match_project_working_language(
    tmp_path: Path,
) -> None:
    write_i18n(
        tmp_path,
        """
language: en
models:
  project:
    label: Project
    fields:
      name: Name
      display_name: Display name
""",
    )
    manifest = metadata_manifest(
        working_language="zh-CN",
        i18n="i18n/zh-CN.yaml",
    )

    with pytest.raises(ProjectError, match="does not match working language"):
        load_project_translations(tmp_path, manifest.metadata, plugin())
