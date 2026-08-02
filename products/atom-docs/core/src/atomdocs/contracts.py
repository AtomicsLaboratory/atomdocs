"""Pydantic contracts for the local AtomDocs project manifest."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


class RecordSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    file: Path
    class_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("class_id", "model"),
        serialization_alias="class_id",
    )

    @property
    def model(self) -> str | None:
        return self.class_id


class FileSourceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["file"] = "file"
    path: Path
    media_type: str | None = None


class VirtualSourceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["virtual"]
    adapter: str
    uri: str
    media_type: str = "application/octet-stream"
    capabilities: frozenset[
        Literal[
            "metadata",
            "stream",
            "paginate",
            "query",
            "project",
            "snapshot",
            "watch",
        ]
    ] = frozenset({"metadata", "stream"})
    parameters: dict[str, Any] = Field(default_factory=dict)
    version: str | None = None
    volatile: bool = False
    provider: str | None = None

    @model_validator(mode="after")
    def virtual_source_has_replay_boundary(self) -> "VirtualSourceSpec":
        if not self.adapter.strip() or not self.uri.strip():
            raise ValueError("virtual source adapter and uri must not be empty")
        if not self.volatile and not self.version:
            raise ValueError(
                "virtual source must declare version or set volatile: true"
            )
        secret_names = {
            "api_key",
            "authorization",
            "credential",
            "credentials",
            "password",
            "secret",
            "token",
        }

        def secret_path(value: Any, prefix: str = "parameters") -> str | None:
            if isinstance(value, dict):
                for key, item in value.items():
                    selected = str(key).casefold()
                    path = f"{prefix}.{key}"
                    if selected in secret_names or any(
                        marker in selected
                        for marker in ("password", "secret", "token")
                    ):
                        return path
                    nested = secret_path(item, path)
                    if nested:
                        return nested
            elif isinstance(value, (list, tuple)):
                for index, item in enumerate(value):
                    nested = secret_path(item, f"{prefix}[{index}]")
                    if nested:
                        return nested
            return None

        selected_secret = secret_path(self.parameters)
        if selected_secret:
            raise ValueError(
                f"virtual source credentials must not enter manifest: "
                f"{selected_secret}"
            )
        return self


class ArtifactSourceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["artifact"]
    path: Path
    evidence: Path
    profile: str
    media_type: str | None = None


SourceSpec = Annotated[
    FileSourceSpec | VirtualSourceSpec | ArtifactSourceSpec,
    Field(discriminator="kind"),
]


class DatasetSpec(BaseModel):
    """One named collection of heterogeneous physical or virtual Sources."""

    model_config = ConfigDict(extra="forbid")

    sources: dict[str, SourceSpec]

    @field_validator("sources", mode="before")
    @classmethod
    def expand_source_shorthand(cls, value: Any) -> Any:
        if isinstance(value, dict):
            return {
                source_id: (
                    {"kind": "file", "path": spec}
                    if isinstance(spec, (str, Path))
                    else spec
                )
                for source_id, spec in value.items()
            }
        return value

    @field_validator("sources")
    @classmethod
    def has_named_sources(
        cls,
        value: dict[str, SourceSpec],
    ) -> dict[str, SourceSpec]:
        if any(not source_id.strip() for source_id in value):
            raise ValueError("dataset source ids must not be empty")
        filenames = [
            source.path.as_posix().casefold()
            for source in value.values()
            if isinstance(source, FileSourceSpec)
        ]
        if len(set(filenames)) != len(filenames):
            raise ValueError(
                "dataset file source paths must be unique"
            )
        return value


class ConnectorSpec(BaseModel):
    """Select a Dataset and a domain Connector that emits JSON Records."""

    model_config = ConfigDict(extra="forbid")

    dataset: str
    handler: str
    sources: tuple[str, ...] = ()

    @field_validator("dataset", "handler")
    @classmethod
    def has_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("connector identity values must not be empty")
        return value

    @field_validator("sources")
    @classmethod
    def has_named_source_scope(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not source_id.strip() for source_id in value):
            raise ValueError("connector source ids must not be empty")
        if len(set(value)) != len(value):
            raise ValueError("connector source ids must be unique")
        return value


SlotValueKind = Literal[
    "object",
    "diagnostic_set",
    "scalar",
    "rich_text",
    "entity_reference",
    "table_model",
    "chart_specification",
    "image",
    "block",
    "block_sequence",
]


class SlotBindingSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    provider: str
    value_kind: SlotValueKind = "object"
    property_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("property_id", "property", "field"),
        serialization_alias="property_id",
    )
    class_id: str | None = Field(
        default=None,
        validation_alias=AliasChoices("class_id", "class", "model"),
        serialization_alias="class_id",
    )

    @model_validator(mode="before")
    @classmethod
    def migrate_instance_value_kind(cls, value: Any) -> Any:
        if isinstance(value, dict) and value.get("value_kind") == "instance":
            return {**value, "value_kind": "object"}
        return value

    @model_validator(mode="after")
    def binding_matches_value_kind(self) -> "SlotBindingSpec":
        if not self.provider.strip():
            raise ValueError("slot provider must not be empty")
        if self.value_kind in {"object", "diagnostic_set"}:
            if self.property_id is not None:
                raise ValueError(
                    f"{self.value_kind} slot binding must not select a Property"
                )
        elif not self.property_id:
            raise ValueError(
                f"{self.value_kind} slot binding must select an Object Property"
            )
        if self.value_kind != "object" and self.class_id is not None:
            raise ValueError("only object slot bindings can require a Class")
        return self

    @property
    def field(self) -> str | None:
        return self.property_id

    @property
    def model(self) -> str | None:
        return self.class_id


class GeneratorSpec(BaseModel):
    """Select one plugin Generator and bind non-secret runtime parameters."""

    model_config = ConfigDict(extra="forbid")

    handler: str
    version: str = "1"
    parameters: dict[str, Any] = Field(default_factory=dict)

    @field_validator("handler", "version")
    @classmethod
    def has_generator_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("generator handler and version must not be empty")
        return value

    @model_validator(mode="after")
    def parameters_do_not_contain_credentials(self) -> "GeneratorSpec":
        secret_markers = ("api_key", "authorization", "credential", "password", "secret", "token")

        def find_secret(value: Any, path: str = "parameters") -> str | None:
            if isinstance(value, dict):
                for key, item in value.items():
                    selected = str(key).casefold()
                    child = f"{path}.{key}"
                    if any(marker in selected for marker in secret_markers):
                        return child
                    nested = find_secret(item, child)
                    if nested:
                        return nested
            elif isinstance(value, (list, tuple)):
                for index, item in enumerate(value):
                    nested = find_secret(item, f"{path}[{index}]")
                    if nested:
                        return nested
            return None

        selected = find_secret(self.parameters)
        if selected:
            raise ValueError(f"generator credentials must not enter manifest: {selected}")
        return self


class DraftSpec(BaseModel):
    """One authored Draft whose source compiles to one Content Block Graph."""

    model_config = ConfigDict(extra="forbid")

    title: str
    title_translations: dict[str, str] = Field(default_factory=dict)
    source: str
    template: str | None = None
    folder: str = ""
    order: int = 0

    @field_validator("title", "source")
    @classmethod
    def has_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("draft title and source must not be empty")
        return value

    @field_validator("title_translations")
    @classmethod
    def has_valid_title_translations(cls, value: dict[str, str]) -> dict[str, str]:
        if any(not locale.strip() or not title.strip() for locale, title in value.items()):
            raise ValueError("draft title translations must not be empty")
        return value


class ContentTemplateSpec(BaseModel):
    """Reusable authored source used to initialize a Draft."""

    model_config = ConfigDict(extra="forbid")

    title: str
    source: str
    order: int = 0

    @field_validator("title", "source")
    @classmethod
    def has_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("content template title and source must not be empty")
        return value


class MaterialSpec(BaseModel):
    """Read-only, rebuildable descriptive material derived from one Source."""

    model_config = ConfigDict(extra="forbid")

    title: str
    content: str
    assets: str | None = None
    dataset: str | None = None
    source: str | None = None
    extraction_status: Literal["extracted", "source_only", "failed"] = "extracted"
    size_bytes: int | None = Field(default=None, ge=0)
    order: int = 0

    @field_validator("title", "content")
    @classmethod
    def has_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("material title and content must not be empty")
        return value

    @model_validator(mode="after")
    def valid_origin(self) -> "MaterialSpec":
        if bool(self.dataset) != bool(self.source):
            raise ValueError("material dataset and source must be configured together")
        return self


class ContentSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    templates: dict[str, ContentTemplateSpec] = Field(default_factory=dict)
    materials: dict[str, MaterialSpec] = Field(default_factory=dict)
    drafts: dict[str, DraftSpec] = Field(default_factory=dict)
    entry_draft: str | None = None
    folders: tuple[str, ...] = ()
    folder_translations: dict[str, dict[str, str]] = Field(default_factory=dict)
    components: dict[str, Path] = Field(default_factory=dict)
    slots: dict[str, SlotBindingSpec] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def migrate_pages_to_drafts(cls, value: Any) -> Any:
        """Read schema-v2 Page manifests as Drafts; do not retain two models."""

        if not isinstance(value, dict):
            return value
        migrated = dict(value)
        legacy_pages = migrated.pop("pages", None)
        legacy_entry = migrated.pop("entry_page", None)
        legacy_template = migrated.pop("template", None)
        if "drafts" not in migrated:
            if isinstance(legacy_pages, dict) and legacy_pages:
                drafts: dict[str, Any] = {}
                for draft_id, raw_spec in legacy_pages.items():
                    spec = dict(raw_spec) if isinstance(raw_spec, dict) else {}
                    source = spec.pop("template", None)
                    drafts[draft_id] = {**spec, "source": source}
                migrated["drafts"] = drafts
                migrated["entry_draft"] = legacy_entry or next(iter(drafts))
            elif isinstance(legacy_template, str) and legacy_template.strip():
                migrated["drafts"] = {
                    "document": {
                        "title": Path(legacy_template).name,
                        "source": legacy_template,
                    }
                }
                migrated["entry_draft"] = "document"
        return migrated

    @model_validator(mode="after")
    def valid_resources(self) -> "ContentSpec":
        identities = (*self.templates, *self.materials, *self.drafts)
        if any(not identity.strip() for identity in identities):
            raise ValueError("content resource ids must not be empty")
        if not self.drafts:
            raise ValueError("content requires at least one draft")
        entry_draft = self.entry_draft or next(iter(self.drafts))
        if entry_draft not in self.drafts:
            raise ValueError(f"entry_draft references unknown draft {entry_draft!r}")
        unknown_templates = {
            draft.template
            for draft in self.drafts.values()
            if draft.template is not None and draft.template not in self.templates
        }
        if unknown_templates:
            raise ValueError(
                f"drafts reference unknown templates {sorted(unknown_templates)!r}"
            )
        return self

    @field_validator("folders")
    @classmethod
    def has_valid_folders(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        normalized: list[str] = []
        for folder in value:
            raw_path = PurePosixPath(folder.strip().replace("\\", "/"))
            selected = str(raw_path).strip("/")
            if (
                not selected
                or selected == "."
                or raw_path.is_absolute()
                or ".." in PurePosixPath(selected).parts
            ):
                raise ValueError("content folders must be relative Project paths")
            normalized.append(selected)
        if len(normalized) != len(set(normalized)):
            raise ValueError("content folders must be unique")
        return tuple(normalized)

    @field_validator("folder_translations")
    @classmethod
    def has_valid_folder_translations(
        cls, value: dict[str, dict[str, str]]
    ) -> dict[str, dict[str, str]]:
        for folder, translations in value.items():
            if (
                not folder.strip()
                or "/" in folder
                or any(
                    not locale.strip() or not title.strip()
                    for locale, title in translations.items()
                )
            ):
                raise ValueError(
                    "content folder translations require non-empty folder segments, "
                    "locales and titles"
                )
        return value

    def resolved_entry_draft(self) -> str:
        return self.entry_draft or next(iter(self.drafts))

    @field_validator("slots", mode="before")
    @classmethod
    def expand_slot_shorthand(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        return {
            slot_id: (
                {"provider": binding}
                if isinstance(binding, str)
                else binding
            )
            for slot_id, binding in value.items()
        }

    @field_validator("components")
    @classmethod
    def has_named_components(
        cls, value: dict[str, Path]
    ) -> dict[str, Path]:
        if any(not component_id.strip() for component_id in value):
            raise ValueError("template component ids must not be empty")
        return value


class SemanticStyleSpec(BaseModel):
    """Target-independent presentation intent selected by Content bindings."""

    model_config = ConfigDict(extra="forbid")

    intents: dict[str, Any] = Field(default_factory=dict)
    required_capabilities: tuple[str, ...] = ()

    @field_validator("required_capabilities")
    @classmethod
    def has_unique_capabilities(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item.strip() for item in value):
            raise ValueError("semantic style capabilities must not be empty")
        if len(set(value)) != len(value):
            raise ValueError("semantic style capabilities must be unique")
        return value


class PhysicalStyleSpec(BaseModel):
    """One Target Format native implementation of a Semantic Style."""

    model_config = ConfigDict(extra="forbid")

    native_id: str
    properties: dict[str, Any] = Field(default_factory=dict)

    @field_validator("native_id")
    @classmethod
    def has_native_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("physical style native_id must not be empty")
        return value


class PresentationSpec(BaseModel):
    """One versioned Presentation Profile selected by the project."""

    model_config = ConfigDict(extra="forbid")

    version: str = "1"
    target_format: str
    renderer: str | None = None
    output: Path
    template: Path | None = None
    style_bindings: dict[str, str] = Field(default_factory=dict)
    semantic_styles: dict[str, SemanticStyleSpec] = Field(default_factory=dict)
    physical_styles: dict[str, PhysicalStyleSpec] = Field(default_factory=dict)
    layout: dict[str, Any] = Field(default_factory=dict)
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("physical_styles", mode="before")
    @classmethod
    def expand_physical_style_shorthand(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        return {
            semantic: (
                {"native_id": physical}
                if isinstance(physical, str)
                else physical
            )
            for semantic, physical in value.items()
        }

    @model_validator(mode="after")
    def styles_have_stable_identity(self) -> "PresentationSpec":
        identities = {
            *self.semantic_styles,
            *self.physical_styles,
            *self.style_bindings.values(),
        }
        if any(not identity.strip() for identity in identities):
            raise ValueError("semantic style ids must not be empty")
        return self

    @field_validator("target_format", "version")
    @classmethod
    def non_empty_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("presentation identity values must not be empty")
        return value


class PolicySpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paths: tuple[Path, ...] = ()
    config: Path | None = None


class ChannelSpec(BaseModel):
    """One delivery context selecting compatible Presentation Profiles."""

    model_config = ConfigDict(extra="forbid")

    version: str = "1"
    presentations: tuple[str, ...]
    default: str | None = None
    constraints: dict[str, Any] = Field(default_factory=dict)

    @field_validator("version")
    @classmethod
    def has_channel_version(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("channel version must not be empty")
        return value

    @field_validator("presentations")
    @classmethod
    def has_channel_presentations(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if not value or any(not item.strip() for item in value):
            raise ValueError("channel must select one or more presentation profiles")
        if len(set(value)) != len(value):
            raise ValueError("channel presentation profile ids must be unique")
        return value

    @model_validator(mode="after")
    def default_belongs_to_channel(self) -> "ChannelSpec":
        if self.default is not None and self.default not in self.presentations:
            raise ValueError("channel default must be one of its presentations")
        return self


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
    channels: dict[str, ChannelSpec] = Field(default_factory=dict)
    exports: dict[str, ProjectExportSpec] = Field(default_factory=dict)
    policy: PolicySpec | None = None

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
            *self.channels,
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
        for channel_id, channel in self.channels.items():
            unknown = set(channel.presentations) - set(self.presentations)
            if unknown:
                raise ValueError(
                    f"channel {channel_id!r} selects unknown presentation profiles "
                    f"{sorted(unknown)!r}"
                )
        return self
