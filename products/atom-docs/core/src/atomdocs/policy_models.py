"""Policy diagnostic and result value objects."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import pytest

from atomdocs.errors import (
    Diagnostic,
    DiagnosticEvidence,
    DiagnosticLocation,
    DiagnosticObservation,
    DiagnosticPosition,
    DiagnosticRange,
    DiagnosticRelatedInformation,
    DiagnosticResource,
    DiagnosticRule,
    DiagnosticTraceStep,
    diagnostic_fingerprint,
)
from atomdocs.fingerprints import fingerprint_value
from atomdocs.incremental import IncrementalExecution
from atomdocs.policy_diagnostics import _serializable

PolicyDisposition = Literal["block", "report"]
PolicySeverity = Literal["info", "warning", "error"]
DiagnosticReviewStatus = Literal["open"]


@dataclass(frozen=True, slots=True)
class DiagnosticInstance:
    """A derived diagnostic that content may consume as an explicit Instance."""

    id: str
    assertion_id: str
    severity: PolicySeverity
    disposition: PolicyDisposition
    subject: str
    passed: bool
    message: str
    rule_title: str
    rule_explanation: str
    rule_remediation: str | None = None
    actual: Any = None
    expected: Any = None
    inputs: dict[str, Any] = field(default_factory=dict)
    trace: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    observations: tuple[DiagnosticObservation, ...] = ()
    trace_steps: tuple[DiagnosticTraceStep, ...] = ()
    evidence_refs: tuple[DiagnosticEvidence, ...] = ()
    subject_location: DiagnosticLocation | None = None
    translations: dict[str, dict[str, str]] = field(default_factory=dict)
    source: str = ""
    review_status: DiagnosticReviewStatus = "open"

    @property
    def rule_id(self) -> str:
        """Compatibility alias; a Policy rule is now an assertion."""

        return self.assertion_id

    def as_dict(self) -> dict[str, Any]:
        value = self._value_dict()
        source_path, separator, symbol = self.source.partition("::")
        rule_location = DiagnosticLocation(
            resource=DiagnosticResource(
                kind="assertion",
                id=self.assertion_id,
                path=source_path or None,
            ),
            selection={
                "subject": self.subject,
                "symbol_id": self.source if separator else None,
                "symbol": symbol or None,
            },
        )
        diagnostic = Diagnostic(
            id=self.id,
            code=self.assertion_id,
            category=type(self).__name__,
            producer="atomdocs.policy",
            severity=self.severity,
            layer="data",
            phase="policy",
            subject=self.subject,
            message=self.message,
            location=self.subject_location or rule_location,
            rule=DiagnosticRule(
                kind="policy-assertion",
                id=self.assertion_id,
                title=self.rule_title,
                explanation=self.rule_explanation,
                remediation=self.rule_remediation,
                location=rule_location,
            ),
            verdict="pass" if self.passed else "fail",
            observations=self.observations,
            trace=self.trace_steps,
            evidence=self.evidence,
            evidence_refs=self.evidence_refs,
            blocking=self.disposition == "block" and not self.passed,
            disposition=self.disposition,
            translations=self.translations,
            details={
                "passed": self.passed,
                "actual": _serializable(self.actual),
                "expected": _serializable(self.expected),
                "inputs": {
                    key: _serializable(item) for key, item in self.inputs.items()
                },
                "trace": self.trace,
                "review_status": self.review_status,
            },
        ).as_dict()
        diagnostic.update({key: item for key, item in value.items() if key != "trace"})
        diagnostic["fingerprint"] = diagnostic_fingerprint(diagnostic)
        return diagnostic

    def _value_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "assertion_id": self.assertion_id,
            "rule_id": self.assertion_id,
            "severity": self.severity,
            "disposition": self.disposition,
            "subject": self.subject,
            "passed": self.passed,
            "message": self.message,
            "rule_title": self.rule_title,
            "rule_explanation": self.rule_explanation,
            "rule_remediation": self.rule_remediation,
            "actual": _serializable(self.actual),
            "expected": _serializable(self.expected),
            "inputs": {key: _serializable(value) for key, value in self.inputs.items()},
            "trace": self.trace,
            "evidence": self.evidence,
            "translations": self.translations,
            "source": self.source,
            "review_status": self.review_status,
        }

    def cache_document(self) -> dict[str, Any]:
        """Return the lossless, deterministic form used by the Policy cache."""

        return {
            **self._value_dict(),
            "actual": _typed_value_document(self.actual),
            "expected": _typed_value_document(self.expected),
            "inputs": _typed_value_document(self.inputs),
            "observations": [
                {
                    **item.as_dict(),
                    "actual": _typed_value_document(item.actual),
                    "expected": _typed_value_document(item.expected),
                }
                for item in self.observations
            ],
            "trace_steps": [
                {**item.as_dict(), "value": _typed_value_document(item.value)}
                for item in self.trace_steps
            ],
            "evidence_refs": [item.as_dict() for item in self.evidence_refs],
            "subject_location": (
                self.subject_location.as_dict()
                if self.subject_location is not None
                else None
            ),
        }

    @classmethod
    def from_cache_document(
        cls,
        document: dict[str, Any],
    ) -> "DiagnosticInstance":
        return cls(
            id=_required_text(document, "id"),
            assertion_id=_required_text(document, "assertion_id"),
            severity=_severity(document.get("severity")),
            disposition=_disposition(document.get("disposition")),
            subject=_required_text(document, "subject"),
            passed=bool(document.get("passed")),
            message=_required_text(document, "message"),
            rule_title=_required_text(document, "rule_title"),
            rule_explanation=_required_text(document, "rule_explanation"),
            rule_remediation=_optional_text(document.get("rule_remediation")),
            actual=_typed_value(document.get("actual")),
            expected=_typed_value(document.get("expected")),
            inputs=_typed_value(_object(document.get("inputs"))),
            trace=tuple(str(item) for item in _sequence(document.get("trace"))),
            evidence=tuple(
                str(item) for item in _sequence(document.get("evidence"))
            ),
            observations=tuple(
                _observation(item)
                for item in _object_sequence(document.get("observations"))
            ),
            trace_steps=tuple(
                _trace_step(item)
                for item in _object_sequence(document.get("trace_steps"))
            ),
            evidence_refs=tuple(
                _evidence(item)
                for item in _object_sequence(document.get("evidence_refs"))
            ),
            subject_location=_location(document.get("subject_location")),
            translations={
                str(locale): {
                    str(key): str(value)
                    for key, value in _object(translation).items()
                }
                for locale, translation in _object(
                    document.get("translations")
                ).items()
            },
            source=str(document.get("source", "")),
            review_status="open",
        )

    @property
    def fingerprint(self) -> str:
        return fingerprint_value(self._value_dict())


# Keep the prior public name while callers migrate from a display-only record
# to a real derived Instance.
PolicyDiagnostic = DiagnosticInstance


@dataclass(frozen=True, slots=True)
class PolicyResult:
    paths: tuple[Path, ...]
    exit_code: int
    diagnostics: tuple[DiagnosticInstance, ...] = ()
    fingerprint: str = ""
    execution: IncrementalExecution | None = None
    failure_details: str = ""

    @property
    def passed(self) -> bool:
        return self.exit_code == int(pytest.ExitCode.OK)

    def as_context(self) -> dict[str, tuple[Any, ...]]:
        return {
            "items": tuple(
                diagnostic.message
                for diagnostic in self.diagnostics
                if not diagnostic.passed
            ),
            "rows": (
                ("规则", "结果", "级别", "处置", "对象", "说明"),
                *(
                    (
                        item.rule_id,
                        "通过" if item.passed else "异常",
                        item.severity,
                        item.disposition,
                        item.subject,
                        item.message,
                    )
                    for item in self.diagnostics
                ),
            ),
            "instances": tuple(item.as_dict() for item in self.diagnostics),
            "reportable_instances": tuple(
                item.as_dict()
                for item in self.diagnostics
                if not item.passed and item.disposition == "report"
            ),
        }

    @property
    def diagnostic_instances(self) -> tuple[DiagnosticInstance, ...]:
        return self.diagnostics


def _required_text(document: dict[str, Any], key: str) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"cached Policy Diagnostic requires {key}")
    return value


def _optional_text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _severity(value: Any) -> PolicySeverity:
    if value not in {"info", "warning", "error"}:
        raise ValueError("cached Policy Diagnostic severity is invalid")
    return value


def _disposition(value: Any) -> PolicyDisposition:
    if value not in {"block", "report"}:
        raise ValueError("cached Policy Diagnostic disposition is invalid")
    return value


def _object(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("cached Policy Diagnostic object is invalid")
    return dict(value)


def _sequence(value: Any) -> list[Any] | tuple[Any, ...]:
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise ValueError("cached Policy Diagnostic sequence is invalid")
    return value


def _object_sequence(value: Any) -> tuple[dict[str, Any], ...]:
    selected = _sequence(value)
    if not all(isinstance(item, dict) for item in selected):
        raise ValueError("cached Policy Diagnostic object sequence is invalid")
    return tuple(dict(item) for item in selected)


def _typed_value_document(value: Any) -> Any:
    if isinstance(value, Decimal):
        return {"$atomdocs_type": "decimal", "value": str(value)}
    if isinstance(value, (set, frozenset)):
        items = [_typed_value_document(item) for item in value]
        return {
            "$atomdocs_type": "frozenset" if isinstance(value, frozenset) else "set",
            "items": sorted(
                items,
                key=lambda item: json.dumps(
                    item,
                    ensure_ascii=False,
                    sort_keys=True,
                    default=str,
                ),
            ),
        }
    if isinstance(value, tuple):
        return {
            "$atomdocs_type": "tuple",
            "items": [_typed_value_document(item) for item in value],
        }
    if isinstance(value, dict):
        return {
            str(key): _typed_value_document(item) for key, item in value.items()
        }
    if isinstance(value, list):
        return [_typed_value_document(item) for item in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return {"$atomdocs_type": "string", "value": str(value)}


def _typed_value(value: Any) -> Any:
    if isinstance(value, list):
        return [_typed_value(item) for item in value]
    if isinstance(value, dict):
        selected_type = value.get("$atomdocs_type")
        if selected_type == "decimal":
            return Decimal(str(value.get("value", "0")))
        if selected_type == "string":
            return str(value.get("value", ""))
        if selected_type == "tuple":
            return tuple(_typed_value(item) for item in value.get("items", ()))
        if selected_type in {"set", "frozenset"}:
            items = (_typed_value(item) for item in value.get("items", ()))
            return frozenset(items) if selected_type == "frozenset" else set(items)
        return {str(key): _typed_value(item) for key, item in value.items()}
    return value


def _resource(value: Any) -> DiagnosticResource:
    document = _object(value)
    return DiagnosticResource(
        kind=_required_text(document, "kind"),
        id=_required_text(document, "id"),
        path=_optional_text(document.get("path")),
        uri=_optional_text(document.get("uri")),
        version=_optional_text(document.get("version")),
    )


def _position(value: Any) -> DiagnosticPosition:
    document = _object(value)
    return DiagnosticPosition(
        line=int(document.get("line", 0)),
        character=int(document.get("character", 0)),
    )


def _range(value: Any) -> DiagnosticRange | None:
    if value is None:
        return None
    document = _object(value)
    return DiagnosticRange(
        start=_position(document.get("start")),
        end=_position(document.get("end")),
    )


def _location(value: Any) -> DiagnosticLocation | None:
    if value is None:
        return None
    document = _object(value)
    return DiagnosticLocation(
        resource=_resource(document.get("resource")),
        range=_range(document.get("range")),
        selection=_object(document.get("selection")),
    )


def _observation(document: dict[str, Any]) -> DiagnosticObservation:
    return DiagnosticObservation(
        id=_required_text(document, "id"),
        label=_required_text(document, "label"),
        actual=_typed_value(document.get("actual")),
        expected=_typed_value(document.get("expected")),
        operator=_optional_text(document.get("operator")),
        unit=_optional_text(document.get("unit")),
        actual_label=_optional_text(document.get("actual_label")),
        expected_label=_optional_text(document.get("expected_label")),
    )


def _trace_step(document: dict[str, Any]) -> DiagnosticTraceStep:
    return DiagnosticTraceStep(
        id=_required_text(document, "id"),
        kind=_required_text(document, "kind"),
        label=_required_text(document, "label"),
        description=_optional_text(document.get("description")),
        value=_typed_value(document.get("value")),
        location=_location(document.get("location")),
        inputs=tuple(str(item) for item in _sequence(document.get("inputs"))),
    )


def _evidence(document: dict[str, Any]) -> DiagnosticEvidence:
    location = _location(document.get("location"))
    if location is None:
        raise ValueError("cached Policy Evidence requires a location")
    return DiagnosticEvidence(
        id=_required_text(document, "id"),
        role=_required_text(document, "role"),
        label=_required_text(document, "label"),
        location=location,
        source_locations=tuple(
            selected
            for item in _sequence(document.get("source_locations"))
            if (selected := _location(item)) is not None
        ),
        fingerprint=_optional_text(document.get("fingerprint")),
    )
