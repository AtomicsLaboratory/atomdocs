"""Data-layer contracts derived from Ingestion Records and Pydantic classes."""

from __future__ import annotations

from builtins import property as builtin_property
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ValidationError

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
from atomdocs.ingestion import JsonRecord


FieldKind = Literal["input", "computed"]
RelationKind = Literal["reference"]


@dataclass(frozen=True, slots=True)
class Field:
    """One abstract member declared by a Class."""

    id: str
    kind: FieldKind
    annotation: str
    fingerprint: str
    relation_kind: RelationKind | None = None
    target_class: str | None = None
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

    def property(self, field_id: str) -> Property:
        field = self.class_.field(field_id)
        value = getattr(self._value, field_id)
        json_value = self._value.model_dump(mode="json")[field_id]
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
            source_refs=self.source_refs,
            source_locators=self.source_locators,
            source_fingerprints=self.source_fingerprints,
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


def describe_class(
    class_id: str,
    class_type: type[BaseModel],
    *,
    label: str = "",
    field_labels: dict[str, str] | None = None,
) -> Class:
    labels = field_labels or {}

    def field_definition(
        field_id: str,
        *,
        kind: FieldKind,
        annotation: str,
        extra: Any,
    ) -> Field:
        relation_kind = _relation_kind(extra)
        target_class = _target_class(extra)
        return Field(
            id=field_id,
            kind=kind,
            annotation=annotation,
            relation_kind=relation_kind,
            target_class=target_class,
            label=labels.get(field_id, ""),
            fingerprint=fingerprint_value(
                {
                    "class_id": class_id,
                    "field_id": field_id,
                    "kind": kind,
                    "annotation": annotation,
                    "relation_kind": relation_kind,
                    "target_class": target_class,
                    "label": labels.get(field_id, ""),
                }
            ),
        )

    input_fields = tuple(
        field_definition(
            field_id,
            kind="input",
            annotation=_annotation(field.annotation),
            extra=field.json_schema_extra,
        )
        for field_id, field in class_type.model_fields.items()
    )
    computed_fields = tuple(
        field_definition(
            field_id,
            kind="computed",
            annotation=_annotation(field.return_type),
            extra=field.json_schema_extra,
        )
        for field_id, field in class_type.model_computed_fields.items()
    )
    fields = (*input_fields, *computed_fields)
    return Class(
        id=class_id,
        python_type=class_type,
        fields=fields,
        label=label,
        fingerprint=fingerprint_value(
            {
                "class_id": class_id,
                "python_type": (f"{class_type.__module__}.{class_type.__qualname__}"),
                "fields": [field.fingerprint for field in fields],
                "label": label,
            }
        ),
    )


def materialize_object(
    object_id: str,
    class_definition: Class,
    payload: Any,
    *,
    record_id: str | None = None,
    connector_run_id: str | None = None,
    source_refs: tuple[str, ...] = (),
    source_locators: tuple[str, ...] = (),
    source_fingerprints: tuple[tuple[str, str], ...] = (),
) -> Object:
    value = class_definition.python_type.model_validate(payload)
    selected_record_id = record_id or object_id
    content = {
        "object_id": object_id,
        "record_id": selected_record_id,
        "class_id": class_definition.id,
        "fields": value.model_dump(mode="json"),
        "sources": source_fingerprints,
        "source_locators": source_locators,
    }
    return Object(
        object_id,
        class_definition,
        value,
        fingerprint_value(content),
        selected_record_id,
        connector_run_id,
        source_refs,
        source_locators,
        source_fingerprints,
    )


def materialize_record(
    record: JsonRecord,
    classes: dict[str, Class],
    *,
    source_fingerprints: tuple[tuple[str, str], ...] = (),
    connector_run_id: str | None = None,
    domain_id: str,
) -> tuple[Object | None, DataDiagnostic | None]:
    """Resolve a Record class and materialize one validated Object."""

    class_definition = classes.get(record.class_id)
    if class_definition is None:
        diagnostic = DataDiagnostic(
            code="QG-DATA-CLASS",
            subject=record.id,
            phase="resolve-class",
            message=(
                f"record {record.id!r} selects unknown class "
                f"{record.class_id!r} from domain {domain_id!r}"
            ),
            record_id=record.id,
            class_id=record.class_id,
            source_refs=record.source_refs,
            source_locators=record.source_locators,
        )
        return None, diagnostic
    try:
        object_ = materialize_object(
            record.id,
            class_definition,
            record.payload,
            record_id=record.id,
            connector_run_id=connector_run_id,
            source_refs=record.source_refs,
            source_locators=record.source_locators,
            source_fingerprints=source_fingerprints,
        )
    except ValidationError as exc:
        validation_errors = tuple(
            {
                "loc": tuple(error.get("loc", ())),
                "type": str(error.get("type", "validation_error")),
                "msg": str(error.get("msg", "Validation failed")),
                "input": error.get("input"),
            }
            for error in exc.errors(include_url=False)
        )
        diagnostic = DataDiagnostic(
            code="QG-DATA-CLASS",
            subject=record.id,
            phase="deserialize-validate",
            message=(
                f"record {record.id!r} does not satisfy "
                f"class {record.class_id!r}: {exc}"
            ),
            record_id=record.id,
            class_id=record.class_id,
            source_refs=record.source_refs,
            source_locators=record.source_locators,
            validation_errors=validation_errors,
        )
        return None, diagnostic
    return object_, None


def project_object_graph(
    objects: dict[str, Object],
) -> ObjectGraph:
    relations: list[ObjectRelation] = []
    for object_id, object_ in sorted(objects.items()):
        for field in object_.class_.fields:
            if field.relation_kind is None:
                continue
            value = object_.value(field.id)
            targets = _relation_targets(value, object_id, field.id)
            for target_id in targets:
                target = objects.get(target_id)
                if target is None:
                    raise ValueError(
                        f"object {object_id!r} property {field.id!r} "
                        f"references missing object {target_id!r}"
                    )
                if (
                    field.target_class is not None
                    and target.class_.id != field.target_class
                ):
                    raise ValueError(
                        f"object {object_id!r} property {field.id!r} "
                        f"targets class {target.class_.id!r}, expected "
                        f"{field.target_class!r}"
                    )
                relations.append(
                    ObjectRelation(
                        source_object_id=object_id,
                        field_id=field.id,
                        target_object_id=target_id,
                    )
                )
    selected = tuple(relations)
    nodes = tuple(sorted(objects))
    return ObjectGraph(
        node_ids=nodes,
        relations=selected,
        fingerprint=fingerprint_value(
            {
                "nodes": nodes,
                "relations": [
                    {
                        "source_object": item.source_object_id,
                        "field": item.field_id,
                        "target_object": item.target_object_id,
                        "kind": item.kind,
                    }
                    for item in selected
                ],
            }
        ),
    )


def _annotation(value: Any) -> str:
    return getattr(value, "__qualname__", None) or str(value)


def _relation_kind(extra: Any) -> RelationKind | None:
    if not isinstance(extra, dict):
        return None
    value = extra.get("atomdocs_relation")
    if value is None:
        return None
    if value != "reference":
        raise ValueError(f"unsupported atomdocs relation kind: {value!r}")
    return "reference"


def _target_class(extra: Any) -> str | None:
    if not isinstance(extra, dict):
        return None
    value = extra.get("atomdocs_target_class", extra.get("atomdocs_target_model"))
    return str(value) if value is not None else None


def _relation_targets(
    value: Any,
    object_id: str,
    field_id: str,
) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (tuple, list, set, frozenset)) and all(
        isinstance(item, str) for item in value
    ):
        return tuple(sorted(set(value)))
    raise ValueError(
        f"object {object_id!r} reference Property {field_id!r} "
        "must contain an Object id or a collection of ids"
    )


# Compatibility aliases. Canonical public code should use Class/Object/Property.
Model = Class
Instance = Object
InstanceRelation = ObjectRelation
InstanceGraph = ObjectGraph
describe_model = describe_class
instantiate = materialize_object
instantiate_record = materialize_record
project_instance_graph = project_object_graph
