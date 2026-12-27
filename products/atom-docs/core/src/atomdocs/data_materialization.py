"""Materialize validated Objects from Records and project Object relations."""

from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from atomdocs.data_models import (
    Class,
    DataDiagnostic,
    Object,
    ObjectGraph,
    ObjectRelation,
)
from atomdocs.fingerprints import fingerprint_value
from atomdocs.ingestion import JsonFieldOrigin, JsonRecord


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
    field_origins: dict[str, tuple[JsonFieldOrigin, ...]] | None = None,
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
        "field_origins": {
            field_id: [origin.model_dump(mode="json") for origin in origins]
            for field_id, origins in sorted((field_origins or {}).items())
        },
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
        tuple(sorted((field_origins or {}).items())),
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
            field_origins=record.field_origins,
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
