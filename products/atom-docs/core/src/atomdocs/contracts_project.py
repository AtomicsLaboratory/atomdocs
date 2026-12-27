"""Root Project manifest and downstream structured export contracts."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from atomdocs.contracts_content import ContentSpec
from atomdocs.contracts_generation import GeneratorSpec
from atomdocs.contracts_ingestion import ConnectorSpec, DatasetSpec, RecordSpec
from atomdocs.contracts_publication import (
    ChannelSpec,
    PolicySpec,
    PresentationSpec,
    StyleArchitectureSpec,
)


class StaticAnalysisSpec(BaseModel):
    """Project-selected levels for compiler-owned and plugin Lint rules."""

    model_config = ConfigDict(extra="forbid")

    rules: dict[str, Literal["allow", "info", "warning", "error"]] = Field(
        default_factory=dict
    )

    @field_validator("rules")
    @classmethod
    def rule_ids_are_not_empty(
        cls,
        value: dict[str, Literal["allow", "info", "warning", "error"]],
    ) -> dict[str, Literal["allow", "info", "warning", "error"]]:
        if any(not rule_id.strip() for rule_id in value):
            raise ValueError("static analysis rule ids must not be empty")
        return value


class ProjectMetadataSpec(BaseModel):
    """Project-level authoring metadata kept separate from i18n content."""

    model_config = ConfigDict(extra="forbid")

    working_language: str | None = None
    i18n: Path | None = None

    @model_validator(mode="after")
    def working_language_selects_an_i18n_file(self) -> "ProjectMetadataSpec":
        language = (
            self.working_language.strip()
            if self.working_language is not None
            else ""
        )
        if bool(language) != (self.i18n is not None):
            raise ValueError(
                "metadata.working_language and metadata.i18n must be "
                "configured together"
            )
        if self.working_language is not None and language != self.working_language:
            return self.model_copy(update={"working_language": language})
        return self


class ProjectExportSpec(BaseModel):
    """One versioned structured export consumed by a downstream runtime."""

    model_config = ConfigDict(extra="forbid")

    kind: str
    source: Path
    version: str = "1"
    media_type: Literal["application/json", "application/yaml"] = "application/yaml"

    @field_validator("kind", "version")
    @classmethod
    def has_export_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("project export kind and version must not be empty")
        return value


class BundleAttachmentSpec(BaseModel):
    """One local file or directory of supporting materials included in a delivery bundle."""

    model_config = ConfigDict(extra="forbid")

    source: Path
    target: str = "03-支撑材料"
    glob: str = "*"
    required: bool = True

    @field_validator("target", "glob")
    @classmethod
    def non_empty_bundle_paths(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("bundle attachment target and glob must not be empty")
        return value.strip()


class BundleExtraBuildSpec(BaseModel):
    """Additional draft/channel build whose outputs are bundled (e.g., review checklist)."""

    model_config = ConfigDict(extra="forbid")

    draft: str | None = None
    channel: str | None = None
    profiles: tuple[str, ...] = ()
    category: str = "04-审校与溯源"

    @field_validator("category")
    @classmethod
    def non_empty_category(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("bundle extra build category must not be empty")
        return value.strip()


class BundleSpec(BaseModel):
    """Production delivery bundle specification packaging compiled artifacts and attachments."""

    model_config = ConfigDict(extra="forbid")

    name: str = ""
    version: str = "1"
    output: Path
    format: Literal["zip", "dir"] = "zip"
    draft: str | None = None
    channel: str | None = None
    profiles: tuple[str, ...] = ()
    extra_builds: tuple[BundleExtraBuildSpec, ...] = ()
    include_evidence: bool = True
    attachments: tuple[BundleAttachmentSpec, ...] = ()

    @field_validator("version")
    @classmethod
    def non_empty_version(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("bundle version must not be empty")
        return value.strip()


class ProjectManifest(BaseModel):
    """The complete author-maintained configuration for one local build."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "2"
    domain: str
    metadata: ProjectMetadataSpec = Field(default_factory=ProjectMetadataSpec)
    datasets: dict[str, DatasetSpec] = Field(default_factory=dict)
    connectors: dict[str, ConnectorSpec] = Field(default_factory=dict)
    records: dict[str, RecordSpec] = Field(default_factory=dict)
    generators: dict[str, GeneratorSpec] = Field(default_factory=dict)
    content: ContentSpec
    presentations: dict[str, PresentationSpec]
    style_architectures: dict[str, StyleArchitectureSpec] = Field(default_factory=dict)
    channels: dict[str, ChannelSpec] = Field(default_factory=dict)
    bundles: dict[str, BundleSpec] = Field(default_factory=dict)
    exports: dict[str, ProjectExportSpec] = Field(default_factory=dict)
    policy: PolicySpec | None = None
    analysis: StaticAnalysisSpec = Field(default_factory=StaticAnalysisSpec)

    @field_validator("records", mode="before")
    @classmethod
    def expand_record_shorthand(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        return {
            record_id: {"file": spec} if isinstance(spec, str) else spec
            for record_id, spec in value.items()
        }

    @model_validator(mode="after")
    def manifest_has_stable_local_identity(self) -> "ProjectManifest":
        if self.schema_version != "2":
            raise ValueError(
                f"unsupported atomdocs manifest schema: {self.schema_version}"
            )
        if not self.presentations:
            raise ValueError("at least one presentation profile is required")
        identities = (
            *self.datasets,
            *self.connectors,
            *self.records,
            *self.generators,
            *self.presentations,
            *self.style_architectures,
            *self.channels,
            *self.bundles,
            *self.exports,
        )
        if any(not identity.strip() for identity in identities):
            raise ValueError("manifest ids must not be empty")
        for connector_id, connector in self.connectors.items():
            if connector.dataset not in self.datasets:
                raise ValueError(
                    f"connector {connector_id!r} selects unknown dataset "
                    f"{connector.dataset!r}"
                )
            unknown_sources = set(connector.sources) - set(
                self.datasets[connector.dataset].sources
            )
            if unknown_sources:
                raise ValueError(
                    f"connector {connector_id!r} selects unknown sources "
                    f"{sorted(unknown_sources)!r}"
                )
        for material_id, material in self.content.materials.items():
            if material.dataset is None or material.source is None:
                continue
            dataset = self.datasets.get(material.dataset)
            if dataset is None:
                raise ValueError(
                    f"material {material_id!r} selects unknown dataset "
                    f"{material.dataset!r}"
                )
            if material.source not in dataset.sources:
                raise ValueError(
                    f"material {material_id!r} selects unknown source "
                    f"{material.source!r} in dataset {material.dataset!r}"
                )
        outputs = [spec.output for spec in self.presentations.values()]
        if len(set(outputs)) != len(outputs):
            raise ValueError("presentation outputs must be unique")
        for profile_id, profile in self.presentations.items():
            architecture = self.style_architectures.get(profile.style_architecture)
            if architecture is None:
                raise ValueError(
                    f"presentation {profile_id!r} selects unknown style architecture "
                    f"{profile.style_architecture!r}"
                )
            if architecture.target_format != profile.target_format:
                raise ValueError(
                    f"presentation {profile_id!r} target format does not match "
                    f"style architecture {profile.style_architecture!r}"
                )
        for channel_id, channel in self.channels.items():
            unknown = set(channel.presentations) - set(self.presentations)
            if unknown:
                raise ValueError(
                    f"channel {channel_id!r} selects unknown presentation profiles "
                    f"{sorted(unknown)!r}"
                )
        for bundle_id, bundle in self.bundles.items():
            if bundle.draft is not None and bundle.draft not in self.content.drafts:
                raise ValueError(
                    f"bundle {bundle_id!r} selects unknown draft {bundle.draft!r}"
                )
            if bundle.channel is not None and bundle.channel not in self.channels:
                raise ValueError(
                    f"bundle {bundle_id!r} selects unknown channel {bundle.channel!r}"
                )
            unknown_profiles = set(bundle.profiles) - set(self.presentations)
            if unknown_profiles:
                raise ValueError(
                    f"bundle {bundle_id!r} selects unknown profiles {sorted(unknown_profiles)!r}"
                )
            for extra in bundle.extra_builds:
                if extra.draft is not None and extra.draft not in self.content.drafts:
                    raise ValueError(
                        f"bundle {bundle_id!r} extra_build selects unknown draft {extra.draft!r}"
                    )
                if extra.channel is not None and extra.channel not in self.channels:
                    raise ValueError(
                        f"bundle {bundle_id!r} extra_build selects unknown channel {extra.channel!r}"
                    )
                unknown_extra = set(extra.profiles) - set(self.presentations)
                if unknown_extra:
                    raise ValueError(
                        f"bundle {bundle_id!r} extra_build selects unknown profiles "
                        f"{sorted(unknown_extra)!r}"
                    )
        return self
