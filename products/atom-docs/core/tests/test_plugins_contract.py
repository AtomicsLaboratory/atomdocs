from pydantic import BaseModel
import pytest

from atomdocs import DomainDefinition, DomainPlugin, PluginError


class Project(BaseModel):
    name: str


class Approval(BaseModel):
    decision: str


def test_domain_plugin_separates_plugin_identity_from_semantic_domains() -> None:
    plugin = DomainPlugin(
        id="ict-feasibility",
        models={"project": Project, "approval": Approval},
        domains={
            "project": DomainDefinition("project", "项目"),
            "approval": DomainDefinition("approval", "审批立项"),
        },
        model_domains={
            "project": "project",
            "approval": "approval",
        },
        model_labels={
            "project": "项目",
            "approval": "审批决策",
        },
    ).validate()

    assert plugin.id == "ict-feasibility"
    assert [domain.id for domain in plugin.domain_definitions()] == [
        "project",
        "approval",
    ]
    assert plugin.classes == {"project": Project, "approval": Approval}
    assert plugin.domain_for_class("approval") == "approval"
    assert plugin.label_for_class("approval") == "审批决策"


def test_multi_domain_plugin_must_classify_every_class_once() -> None:
    with pytest.raises(PluginError, match="does not classify Classes: approval"):
        DomainPlugin(
            id="ict-feasibility",
            models={"project": Project, "approval": Approval},
            domains={
                "project": DomainDefinition("project", "项目"),
            },
            model_domains={"project": "project"},
        ).validate()


def test_domain_catalog_values_must_be_domain_definitions() -> None:
    with pytest.raises(PluginError, match="is not a DomainDefinition"):
        DomainPlugin(
            id="ict-feasibility",
            models={"project": Project},
            domains={"project": "项目"},  # type: ignore[dict-item]
            model_domains={"project": "project"},
        ).validate()


def test_legacy_plugin_uses_plugin_id_as_single_domain() -> None:
    plugin = DomainPlugin(
        id="legacy-domain",
        models={"project": Project},
    ).validate()

    assert plugin.domain_for_class("project") == "legacy-domain"
    assert plugin.domain_definitions() == (
        DomainDefinition("legacy-domain", "legacy-domain"),
    )


def test_frozen_plugin_accepts_legacy_font_files_without_restoring_core_ownership(
    tmp_path,
) -> None:
    legacy_font = tmp_path / "legacy-font.otf"
    plugin = DomainPlugin(
        id="legacy-domain",
        models={"project": Project},
        font_files=(legacy_font,),
    ).validate()

    assert plugin.id == "legacy-domain"
    assert "font_files" not in DomainPlugin.__slots__


def test_connector_dependency_has_an_owner_and_existing_file(tmp_path):
    path = tmp_path / "rules.py"
    path.write_text("threshold = 10")
    with pytest.raises(PluginError, match="unknown connector dependency owner"):
        DomainPlugin(id="example", models={}, connector_dependencies={"missing": (path,)}).validate()
    with pytest.raises(PluginError, match="not a file"):
        DomainPlugin(id="example", models={}, connectors={"extract": lambda x: []},
                     connector_dependencies={"extract": (tmp_path / "missing.py",)}).validate()
