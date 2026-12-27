"""Immutable Data-layer definitions, objects, diagnostics, and relations."""

from __future__ import annotations

from builtins import property as builtin_property
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

from atomdocs.errors import (
    Diagnostic,
    DiagnosticEvidence,
    DiagnosticLocation,
    DiagnosticObservation,
    DiagnosticResource,
    DiagnosticRule,
    DiagnosticTraceStep,
    diagnostic_fingerprint,
)
from atomdocs.fingerprints import fingerprint_value
from atomdocs.ingestion import JsonFieldOrigin


FieldKind = Literal["input", "computed"]
RelationKind = Literal["reference"]
DerivationOperator = Literal["sum", "subtract", "multiply", "divide"]
DerivationOperandKind = Literal["property", "related_property", "constant"]


@dataclass(frozen=True, slots=True)
class DerivationOperandDefinition:
    """One declared input position in a Computed Field calculation."""

    kind: DerivationOperandKind
    field_id: str | None = None
    relation_field_id: str | None = None
    constant: Any = None
    label: str = ""
    unit: str = ""
    fingerprint: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "field_id": self.field_id,
            "relation_field_id": self.relation_field_id,
            "constant": self.constant,
            "label": self.label,
            "unit": self.unit,
            "fingerprint": self.fingerprint,
        }


@dataclass(frozen=True, slots=True)
class DerivationDefinition:
    """Stable calculation definition declared by a Computed Field."""

    id: str
    operator: DerivationOperator
    operands: tuple[DerivationOperandDefinition, ...]
    unit: str
    implementation_version: str
    fingerprint: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "operator": self.operator,
            "operands": [operand.as_dict() for operand in self.operands],
            "unit": self.unit,
            "implementation_version": self.implementation_version,
            "fingerprint": self.fingerprint,
        }


@dataclass(frozen=True, slots=True)
class Field:
    """One abstract member declared by a Class."""

    id: str
    kind: FieldKind
    annotation: str
    fingerprint: str
    relation_kind: RelationKind | None = None
    target_class: str | None = None
    derivation: DerivationDefinition | None = None
    label: str = ""

    @property
    def target_model(self) -> str | None:
        """Compatibility spelling for code written before Class terminology."""

        return self.target_class


@dataclass(frozen=True, slots=True)
class Class:
    """An abstract data definition backed by one Pydantic class."""

    id: str
    python_type: type[BaseModel]
    fields: tuple[Field, ...]
    fingerprint: str
    label: str = ""

    def field(self, field_id: str) -> Field:
        try:
            return next(field for field in self.fields if field.id == field_id)
        except StopIteration as exc:
            raise KeyError(field_id) from exc


@dataclass(frozen=True, slots=True)
class Property:
    """One concrete value on an Object, aligned to one abstract Field."""

    id: str
    object_id: str
    class_id: str
    field: Field
    value: Any
    json_value: Any
    fingerprint: str
    record_id: str
    connector_run_id: str | None = None
    source_refs: tuple[str, ...] = ()
    source_locators: tuple[str, ...] = ()
    source_fingerprints: tuple[tuple[str, str], ...] = ()

    @property
    def field_id(self) -> str:
        return self.field.id

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "object_id": self.object_id,
            "class_id": self.class_id,
            "field_id": self.field.id,
            "field_kind": self.field.kind,
            "value": self.json_value,
            "fingerprint": self.fingerprint,
            "record_id": self.record_id,
            "connector_run_id": self.connector_run_id,
            "source_refs": self.source_refs,
            "source_locators": self.source_locators,
            "source_fingerprints": dict(self.source_fingerprints),
        }


@dataclass(frozen=True, slots=True)
class DerivationOperand:
    """One resolved, fingerprinted operand in a calculation instance."""

    id: str
    ordinal: int
    kind: DerivationOperandKind
    label: str
    value: Any
    json_value: Any
    unit: str
    fingerprint: str
    property_id: str | None = None
    object_id: str | None = None
    class_id: str | None = None
    field_id: str | None = None
    record_id: str | None = None
    source_refs: tuple[str, ...] = ()
    source_locators: tuple[str, ...] = ()
    source_fingerprints: tuple[tuple[str, str], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "ordinal": self.ordinal,
            "kind": self.kind,
            "label": self.label,
            "value": self.json_value,
            "unit": self.unit,
            "fingerprint": self.fingerprint,
            "property_id": self.property_id,
            "object_id": self.object_id,
            "class_id": self.class_id,
            "field_id": self.field_id,
            "record_id": self.record_id,
            "source_refs": self.source_refs,
            "source_locators": self.source_locators,
            "source_fingerprints": dict(self.source_fingerprints),
        }


@dataclass(frozen=True, slots=True)
class PropertyDerivation:
    """A replayed calculation producing exactly one Computed Property."""

    id: str
    definition: DerivationDefinition
    result_property_id: str
    result_object_id: str
    result_class_id: str
    result_field_id: str
    result_value: Any
    result_json_value: Any
    operands: tuple[DerivationOperand, ...]
    formula: str
    fingerprint: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "definition_id": self.definition.id,
            "definition_fingerprint": self.definition.fingerprint,
            "operator": self.definition.operator,
            "unit": self.definition.unit,
            "implementation_version": self.definition.implementation_version,
            "result_property_id": self.result_property_id,
            "result_object_id": self.result_object_id,
            "result_class_id": self.result_class_id,
            "result_field_id": self.result_field_id,
            "result_value": self.result_json_value,
            "formula": self.formula,
            "operands": [operand.as_dict() for operand in self.operands],
            "fingerprint": self.fingerprint,
        }


@dataclass(frozen=True, slots=True)
class Object:
    """One concrete, validated runtime object materialized from a Record."""

    id: str
    class_: Class
    _value: BaseModel
    fingerprint: str
    record_id: str
    connector_run_id: str | None = None
    source_refs: tuple[str, ...] = ()
    source_locators: tuple[str, ...] = ()
    source_fingerprints: tuple[tuple[str, str], ...] = ()
    field_origins: tuple[tuple[str, tuple[JsonFieldOrigin, ...]], ...] = ()

    def property(self, field_id: str) -> Property:
        field = self.class_.field(field_id)
        value = getattr(self._value, field_id)
        json_value = self._value.model_dump(mode="json")[field_id]
        origins = dict(self.field_origins).get(field_id, ())
        source_refs = (
            tuple(origin.source_ref for origin in origins)
            if origins
            else self.source_refs
        )
        source_locators = (
            tuple(origin.locator for origin in origins)
            if origins
            else self.source_locators
        )
        fingerprints_by_source = dict(self.source_fingerprints)
        source_fingerprints = tuple(
            (source_ref, fingerprints_by_source[source_ref])
            for source_ref in source_refs
            if source_ref in fingerprints_by_source
        )
        return Property(
            id=f"property:{self.id}#{field.id}",
            object_id=self.id,
            class_id=self.class_.id,
            field=field,
            value=value,
            json_value=json_value,
            fingerprint=fingerprint_value(
                {
                    "object_id": self.id,
                    "object_fingerprint": self.fingerprint,
                    "class_id": self.class_.id,
                    "field_id": field.id,
                    "field_fingerprint": field.fingerprint,
                    "value": json_value,
                }
            ),
            record_id=self.record_id,
            connector_run_id=self.connector_run_id,
            source_refs=source_refs,
            source_locators=source_locators,
            source_fingerprints=source_fingerprints,
        )

    @builtin_property
    def properties(self) -> tuple[Property, ...]:
        return tuple(self.property(field.id) for field in self.class_.fields)

    def value(self, field_id: str) -> Any:
        return self.property(field_id).value

    def as_context(self) -> dict[str, Any]:
        return {property_.field_id: property_.value for property_ in self.properties}

    def source_fingerprint(self, source_id: str) -> str:
        try:
            return dict(self.source_fingerprints)[source_id]
        except KeyError as exc:
            raise KeyError(source_id) from exc

    @builtin_property
    def model(self) -> Class:
        """Compatibility spelling for code written before Class terminology."""

        return self.class_

    def field(self, field_id: str) -> Any:
        """Compatibility value accessor; new code should use property/value."""

        return self.value(field_id)

    def __getattr__(self, name: str) -> Any:
        try:
            return self.value(name)
        except KeyError as exc:
            raise AttributeError(name) from exc


@dataclass(frozen=True, slots=True)
class DataDiagnostic:
    code: str
    subject: str
    phase: str
    message: str
    record_id: str
    class_id: str
    source_refs: tuple[str, ...] = ()
    source_locators: tuple[str, ...] = ()
    validation_errors: tuple[dict[str, Any], ...] = ()
    blocking: bool = True

    @property
    def model_id(self) -> str:
        """Compatibility spelling for existing diagnostic consumers."""

        return self.class_id

    def as_dict(self) -> dict[str, Any]:
        observations = tuple(
            DiagnosticObservation(
                id=f"validation:{index + 1}",
                label=".".join(str(part) for part in error.get("loc", ()))
                or self.class_id,
                actual=error.get("input"),
                expected=error.get("msg"),
                operator="validates",
            )
            for index, error in enumerate(self.validation_errors)
        )
        trace = tuple(
            DiagnosticTraceStep(
                id=f"trace:validation:{index + 1}",
                kind="validation",
                label=str(error.get("msg", "Validation failed")),
                description=str(error.get("type", "validation_error")),
                location=DiagnosticLocation(
                    resource=DiagnosticResource(kind="record", id=self.record_id),
                    selection={"field_path": error.get("loc", ())},
                ),
                inputs=(f"validation:{index + 1}",),
            )
            for index, error in enumerate(self.validation_errors)
        )
        evidence_refs = tuple(
            DiagnosticEvidence(
                id=source_id,
                role="record-source",
                label=source_id,
                location=DiagnosticLocation(
                    resource=DiagnosticResource(kind="source", id=source_id),
                    selection={
                        "locator": (
                            self.source_locators[index]
                            if index < len(self.source_locators)
                            else None
                        ),
                        "record_id": self.record_id,
                    },
                ),
            )
            for index, source_id in enumerate(self.source_refs)
        )
        rule_title = (
            "Record 必须选择已声明的 Class"
            if self.phase == "resolve-class"
            else "Record 必须满足 Class Schema 与 Validator"
        )
        rule_explanation = (
            "解析 Record 的 class_id，并确认它存在于当前 Domain 的 Class Registry。"
            if self.phase == "resolve-class"
            else "使用 Pydantic Class 反序列化 Record，并执行 Schema、Field 与 Model Validator。"
        )
        document = Diagnostic(
            code=self.code,
            category=type(self).__name__,
            producer="atomdocs.data",
            severity="error",
            layer="data",
            phase=self.phase,
            subject=self.subject,
            message=self.message,
            location=DiagnosticLocation(
                resource=DiagnosticResource(
                    kind="record",
                    id=self.record_id,
                ),
                selection={
                    "class_id": self.class_id,
                    "source_refs": self.source_refs,
                },
            ),
            rule=DiagnosticRule(
                kind=(
                    "schema"
                    if self.phase == "resolve-class"
                    else "schema-field-model-validator"
                ),
                id=f"{self.code}:{self.class_id}",
                title=rule_title,
                explanation=rule_explanation,
                location=DiagnosticLocation(
                    resource=DiagnosticResource(kind="model", id=self.class_id),
                    selection={},
                ),
            ),
            verdict="fail",
            observations=observations,
            trace=trace,
            evidence=self.source_refs,
            evidence_refs=evidence_refs,
            blocking=self.blocking,
            disposition="block" if self.blocking else "report",
            details={
                "record_id": self.record_id,
                "class_id": self.class_id,
                "source_refs": self.source_refs,
                "source_locators": self.source_locators,
                "validation_errors": self.validation_errors,
            },
        ).as_dict()
        document.update(
            {
                "record_id": self.record_id,
                "class_id": self.class_id,
                "source_refs": self.source_refs,
                "source_locators": self.source_locators,
                "validation_errors": self.validation_errors,
                "blocking": self.blocking,
            }
        )
        document["fingerprint"] = diagnostic_fingerprint(document)
        return document


@dataclass(frozen=True, slots=True)
class ObjectRelation:
    source_object_id: str
    field_id: str
    target_object_id: str
    kind: RelationKind = "reference"

    @property
    def source_id(self) -> str:
        return self.source_object_id

    @property
    def target_id(self) -> str:
        return self.target_object_id


@dataclass(frozen=True, slots=True)
class ObjectGraph:
    node_ids: tuple[str, ...]
    relations: tuple[ObjectRelation, ...]
    fingerprint: str

    def outgoing(self, object_id: str) -> tuple[ObjectRelation, ...]:
        return tuple(
            relation
            for relation in self.relations
            if relation.source_object_id == object_id
        )
