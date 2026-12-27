"""Manifest contracts for Presentation Profiles, Channels, and Policy."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class RegisteredStyleSpec(BaseModel):
    """One complete, context-free style in an external style table."""

    model_config = ConfigDict(extra="forbid")

    element_types: tuple[str, ...]
    intents: dict[str, Any] = Field(default_factory=dict)
    required_capabilities: tuple[str, ...] = ()
    native_id: str
    properties: dict[str, Any] = Field(default_factory=dict)

    @field_validator("element_types", "required_capabilities")
    @classmethod
    def has_unique_values(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item.strip() for item in value):
            raise ValueError("registered style values must not be empty")
        if len(set(value)) != len(value):
            raise ValueError("registered style values must be unique")
        return value

    @field_validator("native_id")
    @classmethod
    def has_native_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("physical style native_id must not be empty")
        return value


class RegisteredStyleTableSpec(BaseModel):
    """External, versioned table of complete registered styles."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1"
    target_format: str
    registered_styles: dict[str, RegisteredStyleSpec]

    @model_validator(mode="after")
    def has_stable_identities(self) -> "RegisteredStyleTableSpec":
        if self.schema_version != "1":
            raise ValueError("unsupported registered style table schema")
        if not self.registered_styles or any(
            not identity.strip() for identity in self.registered_styles
        ):
            raise ValueError("registered style ids must not be empty")
        return self


class StyleBindingTableSpec(BaseModel):
    """External, versioned selector-to-registered-style bindings."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1"
    bindings: dict[str, str]

    @model_validator(mode="after")
    def has_stable_bindings(self) -> "StyleBindingTableSpec":
        if self.schema_version != "1":
            raise ValueError("unsupported style binding table schema")
        if not self.bindings or any(
            not selector.strip() or not style.strip()
            for selector, style in self.bindings.items()
        ):
            raise ValueError("style bindings must have non-empty identities")
        return self


class NativeElementBindingSpec(BaseModel):
    """One normalization-time native element address."""

    model_config = ConfigDict(extra="forbid")

    kind: str
    target: str
    registered_style: str

    @field_validator("kind", "target", "registered_style")
    @classmethod
    def has_native_binding_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("native element binding values must not be empty")
        return value


class NativeElementBindingTableSpec(BaseModel):
    """External stable element-to-style bindings produced by normalization."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1"
    kind: str = "element-style-bindings"
    bindings: dict[str, NativeElementBindingSpec]

    @model_validator(mode="after")
    def has_unique_targets(self) -> "NativeElementBindingTableSpec":
        if self.schema_version != "1" or self.kind != "element-style-bindings":
            raise ValueError("unsupported native element binding table schema")
        targets = [binding.target for binding in self.bindings.values()]
        if not self.bindings or len(targets) != len(set(targets)):
            raise ValueError("native element bindings must have unique targets")
        return self


class PresentationSpec(BaseModel):
    """One versioned Presentation Profile selected by the project."""

    model_config = ConfigDict(extra="forbid")

    version: str = "1"
    target_format: str
    renderer: str | None = None
    output: Path
    style_architecture: str
    layout: dict[str, Any] = Field(default_factory=dict)
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("target_format", "version", "style_architecture")
    @classmethod
    def non_empty_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("presentation identity values must not be empty")
        return value


class StyleArchitectureSpec(BaseModel):
    """One external registered-style and binding architecture."""

    model_config = ConfigDict(extra="forbid")

    version: str = "1"
    target_format: str
    registered_styles: Path
    bindings: Path
    template: Path | None = None
    normalizer: str | None = None
    reference: Path | None = None
    content: Path | None = None
    inspection: Path | None = None
    qualification: Path | None = None
    normalized_styles: Path | None = None
    native_bindings: Path | None = None

    @field_validator("version", "target_format")
    @classmethod
    def has_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("style architecture identities must not be empty")
        return value

    @model_validator(mode="after")
    def normalizer_requires_complete_engineering_assets(self) -> "StyleArchitectureSpec":
        if self.normalizer is None:
            return self
        required = {
            "reference": self.reference,
            "template": self.template,
            "content": self.content,
            "inspection": self.inspection,
            "qualification": self.qualification,
            "normalized_styles": self.normalized_styles,
            "native_bindings": self.native_bindings,
        }
        missing = sorted(name for name, value in required.items() if value is None)
        if missing:
            raise ValueError(
                "normalized Style Architecture requires complete engineering assets: "
                + ", ".join(missing)
            )
        return self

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
