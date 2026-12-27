"""Ingestion contracts for physical and virtual project Sources."""

from __future__ import annotations

import csv
import io
import json
import mimetypes
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator

from atomdocs.errors import (
    Diagnostic,
    DiagnosticLocation,
    DiagnosticResource,
    diagnostic_fingerprint,
)
from atomdocs.fingerprints import fingerprint_bytes, fingerprint_value


SourceCapability = Literal[
    "metadata",
    "stream",
    "paginate",
    "query",
    "project",
    "snapshot",
    "watch",
]
ResourceKind = Literal["bytes", "text", "record"]
IngestionStatus = Literal["extracting", "extracted", "partial", "failed"]


class JsonFieldOrigin(BaseModel):
    """One field-level source location emitted by a Connector."""

    model_config = ConfigDict(extra="forbid")

    source_ref: str = Field(min_length=1)
    locator: str = Field(min_length=1)


class JsonRecord(BaseModel):
    """One Connector-produced JSON object awaiting Class validation."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    id: str
    class_id: str = Field(
        validation_alias=AliasChoices("class_id", "model"),
        serialization_alias="class_id",
    )
    payload: dict[str, Any]
    source_refs: tuple[str, ...] = ()
    source_locators: tuple[str, ...] = ()
    field_origins: dict[str, tuple[JsonFieldOrigin, ...]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_field_origins(self) -> "JsonRecord":
        payload_fields = set(self.payload)
        declared_sources = set(self.source_refs)
        for field_id, origins in self.field_origins.items():
            if field_id not in payload_fields:
                raise ValueError(
                    f"field origin {field_id!r} is not present in record payload"
                )
            for origin in origins:
                if origin.source_ref not in declared_sources:
                    raise ValueError(
                        f"field origin source {origin.source_ref!r} is not declared "
                        "in record source_refs"
                    )
        return self

    @property
    def model(self) -> str:
        """Compatibility spelling for Connector payloads using ``model``."""

        return self.class_id


@dataclass(frozen=True, slots=True)
class ParseableResource:
    """One provenance-preserving unit exposed inside Ingestion."""

    id: str
    source_id: str
    media_type: str
    kind: ResourceKind
    value: bytes | str | dict[str, Any]
    locator: str
    fingerprint: str
    parent_id: str | None = None
    version: str | None = None

    @classmethod
    def create(
        cls,
        *,
        id: str,
        source_id: str,
        media_type: str,
        kind: ResourceKind,
        value: bytes | str | dict[str, Any],
        locator: str,
        parent_id: str | None = None,
        version: str | None = None,
    ) -> "ParseableResource":
        return cls(
            id=id,
            source_id=source_id,
            media_type=media_type,
            kind=kind,
            value=value,
            locator=locator,
            fingerprint=fingerprint_value(
                {
                    "source": source_id,
                    "locator": locator,
                    "kind": kind,
                    "value": value,
                    "version": version,
                }
            ),
            parent_id=parent_id,
            version=version,
        )


@dataclass(frozen=True, slots=True)
class SourceMetadata:
    id: str
    uri: str
    media_type: str
    capabilities: frozenset[SourceCapability]
    fingerprint: str
    version: str | None = None
    volatile: bool = False
    provider: str | None = None
    parameters: dict[str, Any] = field(default_factory=dict)
    provenance: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class SourceReader(Protocol):
    metadata: SourceMetadata

    def iter_resources(self) -> Iterable[ParseableResource]: ...


@dataclass(frozen=True, slots=True)
class StaticSourceReader:
    """Small adapter result useful to plugins and deterministic tests."""

    metadata: SourceMetadata
    resources: tuple[ParseableResource, ...]

    def iter_resources(self) -> Iterable[ParseableResource]:
        return iter(self.resources)


@dataclass(frozen=True, slots=True)
class FileSourceReader:
    metadata: SourceMetadata
    path: Path

    def iter_resources(self) -> Iterable[ParseableResource]:
        media_type = self.metadata.media_type
        suffix = self.path.suffix.casefold()
        if suffix == ".json" or media_type == "application/json":
            value = json.loads(self.path.read_text(encoding="utf-8"))
            values = value if isinstance(value, list) else [value]
            for index, item in enumerate(values, start=1):
                if not isinstance(item, dict):
                    raise ValueError(
                        f"JSON Source {self.metadata.id!r} item {index} "
                        "is not an object"
                    )
                yield self._resource(
                    index,
                    "record",
                    dict(item),
                    f"json:{index}",
                    "application/json",
                )
            return
        if suffix in {".jsonl", ".ndjson"} or media_type in {
            "application/jsonl",
            "application/x-ndjson",
        }:
            with self.path.open(encoding="utf-8") as stream:
                for line_number, line in enumerate(stream, start=1):
                    if not line.strip():
                        continue
                    item = json.loads(line)
                    if not isinstance(item, dict):
                        raise ValueError(
                            f"JSONL Source {self.metadata.id!r} line "
                            f"{line_number} is not an object"
                        )
                    yield self._resource(
                        line_number,
                        "record",
                        dict(item),
                        f"line:{line_number}",
                        "application/json",
                    )
            return
        if suffix == ".csv" or media_type == "text/csv":
            with self.path.open(encoding="utf-8", newline="") as stream:
                reader = csv.DictReader(stream)
                if reader.fieldnames is None:
                    raise ValueError(f"CSV Source {self.metadata.id!r} has no header")
                for row_number, row in enumerate(reader, start=2):
                    yield self._resource(
                        row_number,
                        "record",
                        dict(row),
                        f"row:{row_number}",
                        "application/json",
                    )
            return
        if media_type.startswith("text/"):
            yield self._resource(
                1,
                "text",
                self.path.read_text(encoding="utf-8"),
                "document",
                media_type,
            )
            return
        yield self._resource(
            1,
            "bytes",
            self.path.read_bytes(),
            "document",
            media_type,
        )

    def _resource(
        self,
        index: int,
        kind: ResourceKind,
        value: bytes | str | dict[str, Any],
        locator: str,
        media_type: str,
    ) -> ParseableResource:
        return ParseableResource.create(
            id=f"{self.metadata.id}:{index}",
            source_id=self.metadata.id,
            media_type=media_type,
            kind=kind,
            value=value,
            locator=locator,
            version=self.metadata.version,
        )


@dataclass(frozen=True, slots=True)
class Source:
    id: str
    reader: SourceReader
    path: Path | None = None

    @property
    def metadata(self) -> SourceMetadata:
        return self.reader.metadata

    @property
    def media_type(self) -> str:
        return self.metadata.media_type

    @property
    def fingerprint(self) -> str:
        return self.metadata.fingerprint

    @property
    def uri(self) -> str:
        return self.metadata.uri

    @property
    def capabilities(self) -> frozenset[SourceCapability]:
        return self.metadata.capabilities

    @property
    def volatile(self) -> bool:
        return self.metadata.volatile

    def iter_resources(self) -> Iterable[ParseableResource]:
        return self.reader.iter_resources()


@dataclass(frozen=True, slots=True)
class Dataset:
    id: str
    sources: tuple[Source, ...]

    def source(self, source_id: str) -> Source:
        try:
            return next(item for item in self.sources if item.id == source_id)
        except StopIteration as exc:
            raise KeyError(source_id) from exc

    def paths(self) -> dict[str, Path]:
        return {
            source.id: source.path
            for source in self.sources
            if source.path is not None
        }


class ConnectorInput:
    """Connector view preserving legacy Path access and rich Source access."""

    def __init__(self, dataset: Dataset) -> None:
        self.dataset = dataset

    def __getitem__(self, source_id: str) -> Path:
        source = self.dataset.source(source_id)
        if source.path is None:
            raise TypeError(
                f"Virtual Source {source_id!r} has no local Path; "
                "use source() or resources()"
            )
        return source.path

    def __iter__(self) -> Iterator[str]:
        return (source.id for source in self.dataset.sources)

    def __len__(self) -> int:
        return len(self.dataset.sources)

    def source(self, source_id: str) -> Source:
        return self.dataset.source(source_id)

    def resources(self, source_id: str) -> Iterable[ParseableResource]:
        return self.source(source_id).iter_resources()


@dataclass(frozen=True, slots=True)
class VirtualSourceRequest:
    id: str
    uri: str
    media_type: str
    capabilities: frozenset[SourceCapability]
    parameters: dict[str, Any]
    version: str | None
    volatile: bool
    provider: str | None = None


@dataclass(frozen=True, slots=True)
class IngestionDiagnostic:
    code: str
    subject: str
    phase: str
    message: str
    source_id: str | None = None
    record_id: str | None = None
    blocking: bool = True

    def as_dict(self) -> dict[str, Any]:
        resource_kind = (
            "record"
            if self.record_id
            else "source"
            if self.source_id
            else "connector"
        )
        resource_id = self.record_id or self.source_id or self.subject
        document = Diagnostic(
            code=self.code,
            category=type(self).__name__,
            producer="atomdocs.ingestion",
            severity="error",
            layer="ingestion",
            phase=self.phase,
            subject=self.subject,
            message=self.message,
            location=DiagnosticLocation(
                resource=DiagnosticResource(
                    kind=resource_kind,
                    id=resource_id,
                ),
                selection={
                    "source_id": self.source_id,
                    "record_id": self.record_id,
                },
            ),
            blocking=self.blocking,
            disposition="block" if self.blocking else "report",
            details={
                "source_id": self.source_id,
                "record_id": self.record_id,
            },
        ).as_dict()
        document.update({
            "source_id": self.source_id,
            "record_id": self.record_id,
            "blocking": self.blocking,
        })
        document["fingerprint"] = diagnostic_fingerprint(document)
        return document


@dataclass(frozen=True, slots=True)
class JsonRecordSequence:
    id: str
    records: tuple[JsonRecord, ...]
    fingerprint: str

    @classmethod
    def create(
        cls,
        sequence_id: str,
        records: Iterable[JsonRecord],
    ) -> "JsonRecordSequence":
        selected = tuple(records)
        return cls(
            id=sequence_id,
            records=selected,
            fingerprint=fingerprint_value(
                [record.model_dump(mode="json") for record in selected]
            ),
        )


@dataclass(frozen=True, slots=True)
class ConnectorRun:
    id: str
    dataset_id: str
    handler: str
    sequence: JsonRecordSequence
    status: IngestionStatus = "extracted"
    source_fingerprints: tuple[tuple[str, str], ...] = ()
    diagnostics: tuple[IngestionDiagnostic, ...] = ()

    @property
    def record_ids(self) -> tuple[str, ...]:
        return tuple(record.id for record in self.sequence.records)

    @property
    def output_fingerprint(self) -> str:
        return self.sequence.fingerprint


def file_source(
    source_id: str,
    path: Path,
    *,
    media_type: str | None = None,
    version: str | None = None,
    provenance: dict[str, Any] | None = None,
) -> Source:
    selected_media_type = media_type or mimetypes.guess_type(path.name)[0] or (
        "application/octet-stream"
    )
    fingerprint = fingerprint_bytes(path.read_bytes())
    metadata = SourceMetadata(
        id=source_id,
        uri=path.as_uri(),
        media_type=selected_media_type,
        capabilities=frozenset({"metadata", "stream", "snapshot"}),
        fingerprint=fingerprint,
        version=version or fingerprint,
        provenance=provenance or {},
    )
    return Source(
        source_id,
        FileSourceReader(metadata, path),
        path,
    )


def resource_bytes(resource: ParseableResource) -> bytes:
    if isinstance(resource.value, bytes):
        return resource.value
    if isinstance(resource.value, str):
        return resource.value.encode("utf-8")
    return json.dumps(
        dict(resource.value),
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")


def resource_text(resource: ParseableResource) -> str:
    if isinstance(resource.value, str):
        return resource.value
    if isinstance(resource.value, bytes):
        return resource.value.decode("utf-8")
    buffer = io.StringIO()
    json.dump(dict(resource.value), buffer, ensure_ascii=False, sort_keys=True)
    return buffer.getvalue()
