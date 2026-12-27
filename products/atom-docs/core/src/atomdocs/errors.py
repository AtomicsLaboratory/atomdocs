"""Structured failures emitted by the AtomDocs compiler."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from atomdocs.fingerprints import fingerprint_value


DiagnosticLayer = Literal["ingestion", "data", "composition", "publication"]
DiagnosticSeverity = Literal["error", "warning", "info"]
DiagnosticDisposition = Literal["block", "report"]
DiagnosticVerdict = Literal["pass", "fail", "indeterminate"]
GATE_PREFIX = re.compile(r"^\[(?P<code>[A-Z][A-Z0-9-]+)\]\s*(?P<message>.*)$", re.S)


def diagnostic_fingerprint(document: dict[str, Any]) -> str:
    """Fingerprint every Diagnostic field except the fingerprint itself."""

    return fingerprint_value(
        {key: value for key, value in document.items() if key != "fingerprint"}
    )


@dataclass(frozen=True, slots=True)
class DiagnosticPosition:
    """Zero-based position in a text resource."""

    line: int
    character: int

    def as_dict(self) -> dict[str, int]:
        return {
            "line": self.line,
            "character": self.character,
        }


@dataclass(frozen=True, slots=True)
class DiagnosticRange:
    """Zero-based, end-exclusive text range compatible with LSP locations."""

    start: DiagnosticPosition
    end: DiagnosticPosition

    @classmethod
    def from_offsets(
        cls,
        source: str,
        start: int,
        end: int,
    ) -> "DiagnosticRange":
        bounded_start = min(max(0, start), len(source))
        bounded_end = min(max(bounded_start, end), len(source))

        def position(offset: int) -> DiagnosticPosition:
            prefix = source[:offset]
            return DiagnosticPosition(
                line=prefix.count("\n"),
                character=len(prefix.rsplit("\n", 1)[-1]),
            )

        return cls(position(bounded_start), position(bounded_end))

    def as_dict(self) -> dict[str, dict[str, int]]:
        return {
            "start": self.start.as_dict(),
            "end": self.end.as_dict(),
        }


@dataclass(frozen=True, slots=True)
class DiagnosticResource:
    """Stable identity of a file or compiler resource."""

    kind: str
    id: str
    path: str | None = None
    uri: str | None = None
    version: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        return {
            "kind": self.kind,
            "id": self.id,
            "path": self.path,
            "uri": self.uri,
            "version": self.version,
        }


@dataclass(frozen=True, slots=True)
class DiagnosticLocation:
    """Primary or related location in an AtomDocs resource."""

    resource: DiagnosticResource
    range: DiagnosticRange | None = None
    selection: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "resource": self.resource.as_dict(),
            "range": self.range.as_dict() if self.range is not None else None,
            "selection": dict(self.selection),
        }


@dataclass(frozen=True, slots=True)
class DiagnosticRelatedInformation:
    """A message bound to another resource location."""

    message: str
    location: DiagnosticLocation

    def as_dict(self) -> dict[str, Any]:
        return {
            "message": self.message,
            "location": self.location.as_dict(),
        }


@dataclass(frozen=True, slots=True)
class DiagnosticRule:
    """Human-readable rule definition that produced a Diagnostic."""

    kind: str
    id: str
    title: str
    explanation: str
    location: DiagnosticLocation | None = None
    remediation: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "id": self.id,
            "title": self.title,
            "explanation": self.explanation,
            "location": self.location.as_dict() if self.location is not None else None,
            "remediation": self.remediation,
        }


@dataclass(frozen=True, slots=True)
class DiagnosticObservation:
    """One named value or comparison used to reach a verdict."""

    id: str
    label: str
    actual: Any = None
    expected: Any = None
    operator: str | None = None
    unit: str | None = None
    actual_label: str | None = None
    expected_label: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "actual": self.actual,
            "expected": self.expected,
            "operator": self.operator,
            "unit": self.unit,
            "actual_label": self.actual_label,
            "expected_label": self.expected_label,
        }


@dataclass(frozen=True, slots=True)
class DiagnosticTraceStep:
    """One ordered derivation step in a Diagnostic explanation path."""

    id: str
    kind: str
    label: str
    description: str | None = None
    value: Any = None
    location: DiagnosticLocation | None = None
    inputs: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "description": self.description,
            "value": self.value,
            "location": self.location.as_dict() if self.location is not None else None,
            "inputs": self.inputs,
        }


@dataclass(frozen=True, slots=True)
class DiagnosticEvidence:
    """Evidence identity plus the source locations from which it was derived."""

    id: str
    role: str
    label: str
    location: DiagnosticLocation
    source_locations: tuple[DiagnosticLocation, ...] = ()
    fingerprint: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "role": self.role,
            "label": self.label,
            "location": self.location.as_dict(),
            "source_locations": tuple(item.as_dict() for item in self.source_locations),
            "fingerprint": self.fingerprint,
        }


@dataclass(frozen=True, slots=True)
class Diagnostic:
    """One versioned, machine-readable compiler or authoring diagnostic."""

    code: str
    category: str
    message: str
    severity: DiagnosticSeverity = "error"
    producer: str = "atomdocs"
    layer: DiagnosticLayer | None = None
    phase: str | None = None
    subject: str | None = None
    location: DiagnosticLocation | None = None
    related_information: tuple[DiagnosticRelatedInformation, ...] = ()
    evidence: tuple[str, ...] = ()
    rule: DiagnosticRule | None = None
    verdict: DiagnosticVerdict | None = None
    observations: tuple[DiagnosticObservation, ...] = ()
    trace: tuple[DiagnosticTraceStep, ...] = ()
    evidence_refs: tuple[DiagnosticEvidence, ...] = ()
    blocking: bool = True
    disposition: DiagnosticDisposition = "block"
    translations: dict[str, dict[str, str]] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)
    id: str | None = None
    schema_version: str = "2"

    @property
    def identity(self) -> str:
        if self.id:
            return self.id
        location = self.location.as_dict() if self.location is not None else None
        fingerprint = fingerprint_value(
            {
                "producer": self.producer,
                "code": self.code,
                "layer": self.layer,
                "phase": self.phase,
                "subject": self.subject,
                "location": location,
            }
        ).removeprefix("sha256:")
        return f"{self.code}:{fingerprint[:16]}"

    def as_dict(self) -> dict[str, Any]:
        document: dict[str, Any] = {
            "schema_version": self.schema_version,
            "id": self.identity,
            "code": self.code,
            "category": self.category,
            "producer": self.producer,
            "severity": self.severity,
            "layer": self.layer,
            "phase": self.phase,
            "subject": self.subject,
            "message": self.message,
            "location": self.location.as_dict() if self.location is not None else None,
            "related_information": tuple(
                item.as_dict() for item in self.related_information
            ),
            "evidence": self.evidence,
            "rule": self.rule.as_dict() if self.rule is not None else None,
            "verdict": self.verdict,
            "observations": tuple(item.as_dict() for item in self.observations),
            "trace": tuple(item.as_dict() for item in self.trace),
            "evidence_refs": tuple(item.as_dict() for item in self.evidence_refs),
            "blocking": self.blocking,
            "disposition": self.disposition,
            "translations": {
                locale: dict(translation)
                for locale, translation in self.translations.items()
            },
            "details": dict(self.details),
        }
        document["fingerprint"] = diagnostic_fingerprint(document)
        return document


class AtomDocsError(Exception):
    """Base class for expected build failures."""

    diagnostic_code = "ATOMDOCS"
    diagnostic_layer: DiagnosticLayer | None = None

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        layer: DiagnosticLayer | None = None,
        subject: str | None = None,
        path: str | Path | None = None,
        phase: str | None = None,
        severity: DiagnosticSeverity = "error",
        producer: str = "atomdocs",
        resource_kind: str = "file",
        resource_id: str | None = None,
        range: DiagnosticRange | None = None,
        related_information: tuple[DiagnosticRelatedInformation, ...] = (),
        evidence: tuple[str, ...] = (),
        blocking: bool = True,
        disposition: DiagnosticDisposition = "block",
        details: dict[str, Any] | None = None,
    ) -> None:
        marker = GATE_PREFIX.match(message)
        diagnostic_message = marker.group("message") if marker else message
        diagnostic_code = code or (
            marker.group("code") if marker else self.diagnostic_code
        )
        selected_path = str(path) if path is not None else None
        location = DiagnosticLocation(
            DiagnosticResource(
                kind=(
                    resource_kind
                    if selected_path is not None
                    or resource_id is not None
                    or range is not None
                    else "project"
                ),
                id=resource_id or selected_path or subject or "project",
                path=selected_path,
            ),
            range=range,
        )
        self.diagnostic = Diagnostic(
            code=diagnostic_code,
            category=type(self).__name__,
            message=diagnostic_message,
            severity=severity,
            producer=producer,
            layer=layer if layer is not None else self.diagnostic_layer,
            phase=phase,
            subject=subject,
            location=location,
            related_information=related_information,
            evidence=evidence,
            blocking=blocking,
            disposition=disposition,
            details=details or {},
        )
        super().__init__(message)


class ProjectError(AtomDocsError):
    """The local project or its manifest is invalid."""

    diagnostic_code = "ATOMDOCS-PROJECT"


class PluginError(AtomDocsError):
    """A domain or renderer plugin cannot be resolved."""

    diagnostic_code = "ATOMDOCS-PLUGIN"


class RecordError(AtomDocsError):
    """A YAML record cannot be loaded or instantiated."""

    diagnostic_code = "ATOMDOCS-RECORD"
    diagnostic_layer = "data"


class IngestionError(AtomDocsError):
    """A Source, Connector, or Record Envelope cannot be ingested."""

    diagnostic_code = "ATOMDOCS-INGESTION"
    diagnostic_layer = "ingestion"


class ContentError(AtomDocsError):
    """A content input, Block parse, or Slot binding is invalid."""

    diagnostic_code = "ATOMDOCS-CONTENT"
    diagnostic_layer = "composition"


class PolicyError(AtomDocsError):
    """One or more pytest policies failed."""

    diagnostic_code = "ATOMDOCS-POLICY"
    diagnostic_layer = "composition"


class AnalysisError(AtomDocsError):
    """A static Analysis Pass is invalid or emitted blocking findings."""

    diagnostic_code = "ATOMDOCS-ANALYSIS"


class PresentationError(AtomDocsError):
    """The content cannot be rendered into an artifact."""

    diagnostic_code = "ATOMDOCS-PRESENTATION"
    diagnostic_layer = "publication"


class StyleNormalizationError(AtomDocsError):
    """A reference document cannot be normalized or exactly qualified."""

    diagnostic_code = "ATOMDOCS-STYLE-NORMALIZATION"
    diagnostic_layer = "publication"
