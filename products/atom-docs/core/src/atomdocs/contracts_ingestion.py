"""Manifest contracts for Datasets, Sources, Records, and Connectors."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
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


class SourceRevisionActorSpec(BaseModel):
    """One explicitly qualified author identity attached to a Source change."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1)
    identity_basis: Literal[
        "authenticated-account",
        "local-profile",
        "system-user",
        "declared",
        "agent",
        "unknown-external-process",
    ]


class SourceOriginSpec(BaseModel):
    """Immutable evidence describing how an editable file entered a Project."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["authored", "copied"]
    recorded_at: datetime
    actor: SourceRevisionActorSpec
    locator: str | None = None
    fingerprint: str | None = None

    @model_validator(mode="after")
    def copied_origin_has_external_evidence(self) -> "SourceOriginSpec":
        if self.kind == "copied" and (
            not (self.locator or "").strip()
            or not (self.fingerprint or "").startswith("sha256:")
        ):
            raise ValueError(
                "copied Source origin requires locator and sha256 fingerprint"
            )
        return self


class SourceRevisionSpec(BaseModel):
    """One immutable authoring revision in a stable file Source identity."""

    model_config = ConfigDict(extra="forbid")

    fingerprint: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    parent_fingerprint: str | None = Field(
        default=None,
        pattern=r"^sha256:[0-9a-f]{64}$",
    )
    recorded_at: datetime
    actor: SourceRevisionActorSpec
    channel: Literal[
        "create",
        "import",
        "edit",
        "replace",
        # Historical channel identifiers are part of immutable revision evidence.
        "studio-create",
        "studio-import",
        "studio-editor",
        "studio-replace",
        "agent",
        "external-editor",
    ]


class FileSourceProvenanceSpec(BaseModel):
    """Origin and append-only revision evidence for a local source file."""

    model_config = ConfigDict(extra="forbid")

    origin: SourceOriginSpec
    revisions: tuple[SourceRevisionSpec, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def revisions_form_one_fingerprint_chain(self) -> "FileSourceProvenanceSpec":
        for index, revision in enumerate(self.revisions):
            expected_parent = (
                None if index == 0 else self.revisions[index - 1].fingerprint
            )
            if revision.parent_fingerprint != expected_parent:
                raise ValueError(
                    "Source revisions must form one ordered fingerprint chain"
                )
        if (
            self.origin.kind == "copied"
            and self.origin.fingerprint != self.revisions[0].fingerprint
        ):
            raise ValueError(
                "copied Source origin fingerprint must match its first revision"
            )
        return self


class FileSourceSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["file"] = "file"
    path: Path
    media_type: str | None = None
    version: str | None = Field(default=None, min_length=1)
    provenance: FileSourceProvenanceSpec | None = None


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
