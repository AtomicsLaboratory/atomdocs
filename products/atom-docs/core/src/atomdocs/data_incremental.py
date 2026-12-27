"""Persistent incremental Record-to-Object materialization."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from atomdocs.data_materialization import (
    materialize_object,
    materialize_record,
    project_object_graph,
)
from atomdocs.data_models import (
    Class,
    DataDiagnostic,
    Object,
    ObjectGraph,
    ObjectRelation,
)
from atomdocs.fingerprints import fingerprint_value
from atomdocs.incremental import (
    BuildArtifact,
    BuildNode,
    IncrementalExecution,
    IncrementalExecutor,
    implementation_fingerprint,
    project_artifact_store,
)
from atomdocs.ingestion import JsonRecord


def materialize_records_incremental(
    *,
    project_root: Path,
    records: dict[str, JsonRecord],
    classes: dict[str, Class],
    source_fingerprints: dict[str, tuple[tuple[str, str], ...]],
    connector_runs: dict[str, str],
    domain_id: str,
) -> tuple[
    dict[str, Object],
    tuple[DataDiagnostic, ...],
    ObjectGraph,
    IncrementalExecution,
]:
    """Materialize dirty Records and their Object Graph as independent nodes."""

    inputs: list[BuildArtifact] = []
    nodes: list[BuildNode] = []
    for record_id, record in sorted(records.items()):
        connector_run_id = connector_runs.get(record_id, "unassigned")
        input_artifact = BuildArtifact.input(
            key=f"record-input:{record.id}",
            kind="json-record",
            payload={
                "record": record.model_dump(mode="json"),
                "source_fingerprints": source_fingerprints[record.id],
                "class_fingerprint": (
                    classes[record.class_id].fingerprint
                    if record.class_id in classes
                    else None
                ),
                "class_implementation": (
                    implementation_fingerprint(classes[record.class_id].python_type)
                    if record.class_id in classes
                    else None
                ),
                "connector_run_id": connector_run_id,
                "domain_id": domain_id,
            },
        )
        inputs.append(input_artifact)
        nodes.append(
            BuildNode(
                key=f"data-object:{record.id}",
                kind="validated-object",
                producer="atomdocs.data-materializer",
                producer_version="2",
                dependencies=(input_artifact.key,),
                action=lambda _dependencies,
                record=record,
                connector_run_id=connector_run_id: _materialization_document(
                    record,
                    classes,
                    source_fingerprints[record.id],
                    connector_run_id,
                    domain_id,
                ),
            )
        )
    object_node_keys = tuple(f"data-object:{record_id}" for record_id in sorted(records))
    nodes.append(
        BuildNode(
            key="data-object-graph",
            kind="object-graph",
            producer="atomdocs.object-graph-projector",
            producer_version="1",
            dependencies=object_node_keys,
            action=lambda dependencies: _object_graph_document(
                _hydrate_objects(
                    records=records,
                    classes=classes,
                    source_fingerprints=source_fingerprints,
                    connector_runs=connector_runs,
                    result_documents={
                        record_id: dependencies[f"data-object:{record_id}"].payload
                        for record_id in sorted(records)
                    },
                )[0]
            ),
        )
    )
    execution = IncrementalExecutor(
        project_artifact_store(project_root, "data")
    ).execute(nodes, inputs=inputs)
    objects, diagnostics = _hydrate_objects(
        records=records,
        classes=classes,
        source_fingerprints=source_fingerprints,
        connector_runs=connector_runs,
        result_documents={
            record_id: execution.artifact(f"data-object:{record_id}").payload
            for record_id in sorted(records)
        },
    )
    object_graph, graph_diagnostic = _hydrate_object_graph(
        execution.artifact("data-object-graph").payload
    )
    if graph_diagnostic is not None:
        diagnostics.append(graph_diagnostic)
    return objects, tuple(diagnostics), object_graph, execution


def _hydrate_objects(
    *,
    records: dict[str, JsonRecord],
    classes: dict[str, Class],
    source_fingerprints: dict[str, tuple[tuple[str, str], ...]],
    connector_runs: dict[str, str],
    result_documents: dict[str, Any],
) -> tuple[dict[str, Object], list[DataDiagnostic]]:
    objects: dict[str, Object] = {}
    diagnostics: list[DataDiagnostic] = []
    for record_id, record in sorted(records.items()):
        result = _object(result_documents[record_id], "Data Object")
        raw_object = result.get("object")
        raw_diagnostic = result.get("diagnostic")
        if raw_object is not None and raw_diagnostic is not None:
            raise ValueError("cached Data Object cannot contain object and diagnostic")
        if raw_object is not None:
            class_definition = classes.get(record.class_id)
            if class_definition is None:
                raise ValueError("cached Data Object selects a missing Class")
            object_document = _object(raw_object, "Object")
            if _text(object_document, "id") != record.id:
                raise ValueError("cached Data Object identity does not match")
            object_ = materialize_object(
                record.id,
                class_definition,
                record.payload,
                record_id=record.id,
                connector_run_id=connector_runs.get(record.id, "unassigned"),
                source_refs=record.source_refs,
                source_locators=record.source_locators,
                source_fingerprints=source_fingerprints[record.id],
                field_origins=record.field_origins,
            )
            if object_.fingerprint != _text(object_document, "fingerprint"):
                raise ValueError("cached Data Object fingerprint does not match")
            objects[record.id] = object_
        elif raw_diagnostic is not None:
            diagnostic = _data_diagnostic(raw_diagnostic)
            if diagnostic.record_id != record.id:
                raise ValueError("cached Data Diagnostic identity does not match")
            diagnostics.append(diagnostic)
        else:
            raise ValueError("cached Data Object has no result")
    return objects, diagnostics


def _object_graph_document(objects: dict[str, Object]) -> dict[str, Any]:
    diagnostic = None
    try:
        graph = project_object_graph(dict(objects))
    except ValueError as exc:
        diagnostic = DataDiagnostic(
            code="QG-DATA-REFERENCE",
            subject="instance-graph",
            phase="resolve-references",
            message=str(exc),
            record_id="instance-graph",
            class_id="",
        )
        nodes = tuple(sorted(objects))
        graph = ObjectGraph(
            node_ids=nodes,
            relations=(),
            fingerprint=fingerprint_value({"nodes": nodes, "relations": []}),
        )
    return {
        "node_ids": graph.node_ids,
        "relations": [
            {
                "source_object_id": relation.source_object_id,
                "field_id": relation.field_id,
                "target_object_id": relation.target_object_id,
                "kind": relation.kind,
            }
            for relation in graph.relations
        ],
        "fingerprint": graph.fingerprint,
        "diagnostic": (
            {
                "code": diagnostic.code,
                "subject": diagnostic.subject,
                "phase": diagnostic.phase,
                "message": diagnostic.message,
                "record_id": diagnostic.record_id,
                "class_id": diagnostic.class_id,
                "source_refs": diagnostic.source_refs,
                "source_locators": diagnostic.source_locators,
                "validation_errors": diagnostic.validation_errors,
                "blocking": diagnostic.blocking,
            }
            if diagnostic is not None
            else None
        ),
    }


def _hydrate_object_graph(payload: Any) -> tuple[ObjectGraph, DataDiagnostic | None]:
    document = _object(payload, "Object Graph")
    relations = tuple(
        ObjectRelation(
            source_object_id=_text(_object(item, "Object Relation"), "source_object_id"),
            field_id=_text(_object(item, "Object Relation"), "field_id"),
            target_object_id=_text(_object(item, "Object Relation"), "target_object_id"),
            kind=str(_object(item, "Object Relation").get("kind", "reference")),
        )
        for item in _sequence(document.get("relations", ()), "Object Graph relations")
    )
    graph = ObjectGraph(
        node_ids=_text_sequence(document.get("node_ids", ()), "Object Graph node_ids"),
        relations=relations,
        fingerprint=_text(document, "fingerprint"),
    )
    expected_fingerprint = fingerprint_value(
        {
            "nodes": graph.node_ids,
            "relations": [
                {
                    "source_object": item.source_object_id,
                    "field": item.field_id,
                    "target_object": item.target_object_id,
                    "kind": item.kind,
                }
                for item in graph.relations
            ],
        }
    )
    if graph.fingerprint != expected_fingerprint:
        raise ValueError("cached Object Graph fingerprint does not match")
    raw_diagnostic = document.get("diagnostic")
    return graph, _data_diagnostic(raw_diagnostic) if raw_diagnostic is not None else None


def _materialization_document(
    record: JsonRecord,
    classes: dict[str, Class],
    source_fingerprints: tuple[tuple[str, str], ...],
    connector_run_id: str | None,
    domain_id: str,
) -> dict[str, Any]:
    object_, diagnostic = materialize_record(
        record,
        dict(classes),
        source_fingerprints=source_fingerprints,
        connector_run_id=connector_run_id,
        domain_id=domain_id,
    )
    return {
        "object": (
            {
                "id": object_.id,
                "class_id": object_.class_.id,
                "record_payload": record.payload,
                "fingerprint": object_.fingerprint,
            }
            if object_ is not None
            else None
        ),
        "diagnostic": (
            {
                "code": diagnostic.code,
                "subject": diagnostic.subject,
                "phase": diagnostic.phase,
                "message": diagnostic.message,
                "record_id": diagnostic.record_id,
                "class_id": diagnostic.class_id,
                "source_refs": diagnostic.source_refs,
                "source_locators": diagnostic.source_locators,
                "validation_errors": diagnostic.validation_errors,
                "blocking": diagnostic.blocking,
            }
            if diagnostic is not None
            else None
        ),
    }


def _data_diagnostic(raw: Any) -> DataDiagnostic:
    document = _object(raw, "Data Diagnostic")
    return DataDiagnostic(
        code=_text(document, "code"),
        subject=_text(document, "subject"),
        phase=_text(document, "phase"),
        message=_text(document, "message"),
        record_id=_text(document, "record_id"),
        class_id=str(document.get("class_id") or ""),
        source_refs=_text_sequence(document.get("source_refs", ()), "source_refs"),
        source_locators=_text_sequence(
            document.get("source_locators", ()), "source_locators"
        ),
        validation_errors=tuple(
            dict(item)
            for item in _sequence(document.get("validation_errors", ()), "validation_errors")
            if isinstance(item, dict)
        ),
        blocking=_boolean(document, "blocking"),
    )


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"cached {label} must be an Object")
    return value


def _sequence(value: Any, label: str) -> list[Any] | tuple[Any, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"cached Data {label} must be a sequence")
    return value


def _text_sequence(value: Any, label: str) -> tuple[str, ...]:
    selected = _sequence(value, label)
    if any(not isinstance(item, str) for item in selected):
        raise ValueError(f"cached Data {label} must contain text")
    return tuple(selected)


def _text(document: dict[str, Any], key: str) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"cached Data {key} must be non-empty text")
    return value


def _boolean(document: dict[str, Any], key: str) -> bool:
    value = document.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"cached Data {key} must be boolean")
    return value
