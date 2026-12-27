"""Persistent incremental execution for Dataset Connectors."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from atomdocs.fingerprints import fingerprint_bytes

from atomdocs.incremental import (
    BuildArtifact,
    BuildNode,
    IncrementalExecution,
    IncrementalExecutor,
    implementation_fingerprint,
    project_artifact_store,
)
from atomdocs.ingestion import (
    ConnectorRun,
    Dataset,
    IngestionDiagnostic,
    JsonRecord,
    JsonRecordSequence,
)


def run_connector_incremental(
    *,
    project_root: Path,
    connector_id: str,
    dataset: Dataset,
    handler: str,
    connector: object,
    configuration: dict[str, Any],
    run: Callable[[], ConnectorRun],
    implementation_dependencies: tuple[Path, ...] = (),
) -> tuple[ConnectorRun, IncrementalExecution]:
    """Execute a Connector only when its implementation or Sources are dirty."""

    source_document = [
        {
            "id": source.id,
            "fingerprint": source.fingerprint,
            "version": source.reader.metadata.version,
            "volatile": source.reader.metadata.volatile,
        }
        for source in dataset.sources
    ]
    input_artifact = BuildArtifact.input(
        key=f"connector-input:{connector_id}",
        kind="dataset-source-set",
        payload={
            "dataset": dataset.id,
            "sources": source_document,
        },
    )
    node_key = f"connector-run:{connector_id}"
    execution = IncrementalExecutor(
        project_artifact_store(project_root, "ingestion")
    ).execute(
        (
            BuildNode(
                key=node_key,
                kind="json-record-sequence",
                producer=f"atomdocs.connector:{handler}",
                producer_version="1",
                dependencies=(input_artifact.key,),
                configuration={
                    "connector": dict(configuration),
                    "implementation_fingerprint": implementation_fingerprint(connector),
                    "implementation_dependencies": [
                        {"path": str(path.resolve()), "fingerprint": fingerprint_bytes(path.read_bytes())}
                        for path in implementation_dependencies
                    ],
                },
                volatile=any(
                    source.reader.metadata.volatile for source in dataset.sources
                ),
                action=lambda _dependencies: _run_document(run()),
            ),
        ),
        inputs=(input_artifact,),
        targets=(node_key,),
    )
    return _connector_run(execution.artifact(node_key).payload), execution


def _run_document(run: ConnectorRun) -> dict[str, Any]:
    return {
        "id": run.id,
        "dataset_id": run.dataset_id,
        "handler": run.handler,
        "status": run.status,
        "source_fingerprints": run.source_fingerprints,
        "records": [record.model_dump(mode="json") for record in run.sequence.records],
        "sequence_fingerprint": run.sequence.fingerprint,
        "diagnostics": [
            {
                "code": diagnostic.code,
                "subject": diagnostic.subject,
                "phase": diagnostic.phase,
                "message": diagnostic.message,
                "source_id": diagnostic.source_id,
                "record_id": diagnostic.record_id,
                "blocking": diagnostic.blocking,
            }
            for diagnostic in run.diagnostics
        ],
    }


def _connector_run(raw: Any) -> ConnectorRun:
    document = _object(raw, "Connector Run")
    raw_records = document.get("records")
    raw_diagnostics = document.get("diagnostics")
    raw_sources = document.get("source_fingerprints", ())
    if not isinstance(raw_records, list):
        raise ValueError("cached Connector Run records must be a list")
    if not isinstance(raw_diagnostics, list):
        raise ValueError("cached Connector Run diagnostics must be a list")
    if not isinstance(raw_sources, (list, tuple)):
        raise ValueError("cached Connector Run Source fingerprints must be a sequence")
    records = tuple(JsonRecord.model_validate(item) for item in raw_records)
    sequence = JsonRecordSequence.create(_text(document, "id"), records)
    if sequence.fingerprint != _fingerprint(document, "sequence_fingerprint"):
        raise ValueError("cached Connector Run sequence fingerprint does not match")
    sources = tuple(_pair(item, "Source fingerprint") for item in raw_sources)
    diagnostics = tuple(
        IngestionDiagnostic(
            code=_text(item, "code"),
            subject=_text(item, "subject"),
            phase=_text(item, "phase"),
            message=_text(item, "message"),
            source_id=_optional_text(item.get("source_id")),
            record_id=_optional_text(item.get("record_id")),
            blocking=_boolean(item, "blocking"),
        )
        for item in (_object(value, "Connector diagnostic") for value in raw_diagnostics)
    )
    status = _text(document, "status")
    if status not in {"extracting", "extracted", "partial", "failed"}:
        raise ValueError("cached Connector Run status is invalid")
    return ConnectorRun(
        id=sequence.id,
        dataset_id=_text(document, "dataset_id"),
        handler=_text(document, "handler"),
        sequence=sequence,
        status=status,  # type: ignore[arg-type]
        source_fingerprints=sources,
        diagnostics=diagnostics,
    )


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"cached {label} must be an Object")
    return value


def _text(document: dict[str, Any], key: str) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"cached Connector Run {key} must be non-empty text")
    return value


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError("cached Connector Run optional text is invalid")
    return value


def _boolean(document: dict[str, Any], key: str) -> bool:
    value = document.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"cached Connector Run {key} must be boolean")
    return value


def _fingerprint(document: dict[str, Any], key: str) -> str:
    value = _text(document, key)
    digest = value.removeprefix("sha256:")
    if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
        raise ValueError(f"cached Connector Run {key} must use sha256")
    return value


def _pair(value: Any, label: str) -> tuple[str, str]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"cached Connector Run {label} must be a pair")
    first, second = value
    if not isinstance(first, str) or not first or not isinstance(second, str) or not second:
        raise ValueError(f"cached Connector Run {label} must contain text")
    return first, second
