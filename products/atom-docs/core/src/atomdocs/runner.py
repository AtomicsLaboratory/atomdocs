"""Run AtomDocs Connectors as an independent Ingestion/Data boundary."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from atomdocs.contracts import ProjectManifest
from atomdocs.data import (
    Class,
    DataDiagnostic,
    Object,
    ObjectGraph,
    PropertyDerivation,
    describe_class,
    materialize_record,
    project_object_graph,
    project_property_derivations,
)
from atomdocs.errors import ProjectError
from atomdocs.fingerprints import fingerprint_value
from atomdocs.ingestion import (
    ConnectorRun,
    Dataset,
    IngestionDiagnostic,
    JsonRecord,
    JsonRecordSequence,
)
from atomdocs.plugins import DomainPlugin, load_domain
from atomdocs.project import (
    MANIFEST_NAME,
    _load_datasets,
    _run_connector,
    _source_ref_diagnostic,
)


@dataclass(frozen=True, slots=True)
class SourceCoverage:
    dataset_id: str
    source_id: str
    connector_ids: tuple[str, ...]
    material_ids: tuple[str, ...] = ()

    @property
    def covered(self) -> bool:
        return bool(self.connector_ids or self.material_ids)


@dataclass(frozen=True, slots=True)
class ConnectorRunnerResult:
    """In-memory result of one isolated Connector Runner invocation."""

    root: Path
    manifest: ProjectManifest
    plugin: DomainPlugin
    classes: dict[str, Class]
    datasets: dict[str, Dataset]
    connector_runs: dict[str, ConnectorRun]
    record_sequences: dict[str, JsonRecordSequence]
    records: dict[str, JsonRecord]
    objects: dict[str, Object]
    object_graph: ObjectGraph
    derivations: dict[str, PropertyDerivation]
    coverage: tuple[SourceCoverage, ...]
    selected_connector_ids: tuple[str, ...]
    ingestion_diagnostics: tuple[IngestionDiagnostic, ...] = ()
    data_diagnostics: tuple[DataDiagnostic, ...] = ()

    @property
    def models(self) -> dict[str, Class]:
        return self.classes

    @property
    def instances(self) -> dict[str, Object]:
        return self.objects

    @property
    def instance_graph(self) -> ObjectGraph:
        return self.object_graph


class ConnectorRunner:
    """Cloud-function-like Connector execution without Content or Presentation."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        manifest_path = self.root / MANIFEST_NAME
        if not manifest_path.is_file():
            raise ProjectError(f"project manifest not found: {manifest_path}")
        try:
            self.manifest = ProjectManifest.model_validate(
                yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
            )
        except (yaml.YAMLError, ValidationError, OSError) as exc:
            raise ProjectError(f"invalid project manifest {manifest_path}: {exc}") from exc
        self.plugin = load_domain(self.manifest.domain, self.root)
        self.classes = {
            class_id: describe_class(class_id, class_type)
            for class_id, class_type in self.plugin.classes.items()
        }
        self.models = self.classes
        self.datasets = _load_datasets(self.root, self.manifest, self.plugin)

    def coverage(self) -> tuple[SourceCoverage, ...]:
        return source_coverage(self.manifest)

    def run(
        self,
        connector_ids: tuple[str, ...] | list[str] | None = None,
    ) -> ConnectorRunnerResult:
        selected = (
            tuple(self.manifest.connectors)
            if connector_ids is None
            else tuple(dict.fromkeys(connector_ids))
        )
        unknown = set(selected) - set(self.manifest.connectors)
        if unknown:
            raise ProjectError(f"unknown Connector ids: {sorted(unknown)}")

        coverage = self.coverage()
        ingestion_diagnostics = list(coverage_diagnostics(coverage))
        connector_runs: dict[str, ConnectorRun] = {}
        sequences: dict[str, JsonRecordSequence] = {}
        records: dict[str, JsonRecord] = {}
        record_source_fingerprints: dict[str, tuple[tuple[str, str], ...]] = {}
        record_connector_runs: dict[str, str] = {}

        for connector_id in selected:
            spec = self.manifest.connectors[connector_id]
            connector = self.plugin.connectors.get(spec.handler)
            if connector is None:
                sequence = JsonRecordSequence.create(connector_id, ())
                diagnostic = IngestionDiagnostic(
                    code="QG-INGESTION-CONNECTOR",
                    subject=connector_id,
                    phase="resolve",
                    message=(
                        f"connector {connector_id!r} selects unknown domain "
                        f"handler {spec.handler!r}"
                    ),
                )
                connector_runs[connector_id] = ConnectorRun(
                    id=connector_id,
                    dataset_id=spec.dataset,
                    handler=spec.handler,
                    sequence=sequence,
                    status="failed",
                    diagnostics=(diagnostic,),
                )
                sequences[connector_id] = sequence
                ingestion_diagnostics.append(diagnostic)
                continue

            dataset = self.datasets[spec.dataset]
            selected_dataset = (
                Dataset(
                    dataset.id,
                    tuple(dataset.source(source_id) for source_id in spec.sources),
                )
                if spec.sources
                else dataset
            )
            run = _run_connector(
                connector_id,
                spec.handler,
                connector,
                selected_dataset,
            )
            accepted: list[JsonRecord] = []
            diagnostics = list(run.diagnostics)
            source_fingerprints = {
                source.id: source.fingerprint for source in dataset.sources
            }
            for record in run.sequence.records:
                if record.id in records or record.id in self.manifest.records:
                    diagnostics.append(
                        IngestionDiagnostic(
                            code="QG-INGESTION-RECORD",
                            subject=connector_id,
                            phase="envelope",
                            message=f"duplicate JSON record id {record.id!r}",
                            record_id=record.id,
                        )
                    )
                    continue
                diagnostic = _source_ref_diagnostic(connector_id, dataset, record)
                if diagnostic is not None:
                    diagnostics.append(diagnostic)
                    continue
                records[record.id] = record
                record_connector_runs[record.id] = connector_id
                accepted.append(record)
                record_source_fingerprints[record.id] = tuple(
                    (source_ref, source_fingerprints[source_ref])
                    for source_ref in record.source_refs
                )
            sequence = JsonRecordSequence.create(connector_id, accepted)
            sequences[connector_id] = sequence
            status = (
                "partial"
                if diagnostics and accepted
                else "failed"
                if diagnostics
                else "extracted"
            )
            connector_runs[connector_id] = replace(
                run,
                sequence=sequence,
                status=status,
                diagnostics=tuple(diagnostics),
            )
            ingestion_diagnostics.extend(diagnostics)

        objects: dict[str, Object] = {}
        data_diagnostics: list[DataDiagnostic] = []
        for record in records.values():
            object_, diagnostic = materialize_record(
                record,
                self.classes,
                source_fingerprints=record_source_fingerprints[record.id],
                connector_run_id=record_connector_runs.get(record.id),
                domain_id=self.plugin.id,
            )
            if object_ is not None:
                objects[record.id] = object_
            if diagnostic is not None:
                data_diagnostics.append(diagnostic)
        try:
            object_graph = project_object_graph(objects)
        except ValueError as exc:
            data_diagnostics.append(
                DataDiagnostic(
                    code="QG-DATA-REFERENCE",
                    subject="instance-graph",
                    phase="resolve-references",
                    message=str(exc),
                    record_id="instance-graph",
                    class_id="",
                )
            )
            nodes = tuple(sorted(objects))
            object_graph = ObjectGraph(
                node_ids=nodes,
                relations=(),
                fingerprint=fingerprint_value({"nodes": nodes, "relations": []}),
            )
        try:
            derivations = project_property_derivations(objects)
        except ValueError as exc:
            data_diagnostics.append(
                DataDiagnostic(
                    code="QG-DATA-DERIVATION",
                    subject="property-derivations",
                    phase="replay-derivations",
                    message=str(exc),
                    record_id="property-derivations",
                    class_id="",
                )
            )
            derivations = {}

        return ConnectorRunnerResult(
            root=self.root,
            manifest=self.manifest,
            plugin=self.plugin,
            classes=self.classes,
            datasets=self.datasets,
            connector_runs=connector_runs,
            record_sequences=sequences,
            records=records,
            objects=objects,
            object_graph=object_graph,
            derivations=derivations,
            coverage=coverage,
            selected_connector_ids=selected,
            ingestion_diagnostics=tuple(ingestion_diagnostics),
            data_diagnostics=tuple(data_diagnostics),
        )


def source_coverage(manifest: ProjectManifest) -> tuple[SourceCoverage, ...]:
    result: list[SourceCoverage] = []
    for dataset_id, dataset in manifest.datasets.items():
        for source_id in dataset.sources:
            connectors = tuple(
                connector_id
                for connector_id, connector in manifest.connectors.items()
                if connector.dataset == dataset_id
                and (not connector.sources or source_id in connector.sources)
            )
            materials = tuple(
                material_id
                for material_id, material in manifest.content.materials.items()
                if material.dataset == dataset_id and material.source == source_id
            )
            result.append(
                SourceCoverage(dataset_id, source_id, connectors, materials)
            )
    return tuple(result)


def coverage_diagnostics(
    coverage: tuple[SourceCoverage, ...],
) -> tuple[IngestionDiagnostic, ...]:
    return tuple(
        IngestionDiagnostic(
            code="QG-INGESTION-COVERAGE",
            subject=f"{item.dataset_id}/{item.source_id}",
            phase="coverage",
            message=(
                f"source {item.source_id!r} in dataset {item.dataset_id!r} "
                "is not covered by any Connector or Content Material"
            ),
        )
        for item in coverage
        if not item.covered
    )
