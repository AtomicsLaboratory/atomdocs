"""Manifest contracts for Content Slots, Drafts, Templates, and Materials."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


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
    projection: str | None = Field(default=None, min_length=1)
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
        if self.projection is not None and not (self.dataset and self.source):
            raise ValueError("source projection requires a Dataset and Source")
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
