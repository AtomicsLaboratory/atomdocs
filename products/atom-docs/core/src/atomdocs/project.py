"""Load one local AtomDocs project and instantiate its Data layer."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterable

import yaml
from pydantic import ValidationError

from atomdocs.assets import AssetIndex, build_asset_index
from atomdocs.contracts import (
    ArtifactSourceSpec,
    FileSourceSpec,
    ProjectManifest,
    RecordSpec,
    VirtualSourceSpec,
)
from atomdocs.data import (
    Class,
    DataDiagnostic,
    Object,
    ObjectGraph,
    PropertyDerivation,
    describe_class,
    project_property_derivations,
)
from atomdocs.data_incremental import materialize_records_incremental
from atomdocs.errors import IngestionError, ProjectError, RecordError
from atomdocs.fingerprints import fingerprint_bytes, fingerprint_value
from atomdocs.i18n import ProjectTranslations, load_project_translations
from atomdocs.incremental import IncrementalExecution
from atomdocs.ingestion import (
    ConnectorInput,
    ConnectorRun,
    Dataset,
    IngestionDiagnostic,
    JsonRecord,
    JsonRecordSequence,
    Source,
    SourceReader,
    VirtualSourceRequest,
    file_source,
)
from atomdocs.ingestion_incremental import run_connector_incremental
from atomdocs.plugins import DomainPlugin, load_domain
from atomdocs.material_projection import project_materials

MANIFEST_NAME = "atomdocs.yaml"


@dataclass(frozen=True, slots=True)
class ProjectExport:
    """A parsed, fingerprinted Project document for a downstream runtime."""

    id: str
    kind: str
    version: str
    source: str
    media_type: str
    document: dict[str, Any]
    fingerprint: str


@dataclass(frozen=True, slots=True)
class LoadedProject:
    root: Path
    manifest: ProjectManifest
    plugin: DomainPlugin
    translations: ProjectTranslations | None
    classes: dict[str, Class]
    datasets: dict[str, Dataset]
    connector_runs: dict[str, ConnectorRun]
    record_sequences: dict[str, JsonRecordSequence]
    records: dict[str, JsonRecord]
    objects: dict[str, Object]
    object_graph: ObjectGraph
    derivations: dict[str, PropertyDerivation]
    asset_index: AssetIndex
    exports: dict[str, ProjectExport]
    ingestion_diagnostics: tuple[IngestionDiagnostic, ...] = ()
    data_diagnostics: tuple[DataDiagnostic, ...] = ()
    incremental_executions: tuple[IncrementalExecution, ...] = ()

    @property
    def models(self) -> dict[str, Class]:
        """Compatibility view; new code should use ``classes``."""

        return self.classes

    @property
    def instances(self) -> dict[str, Object]:
        """Compatibility view; new code should use ``objects``."""

        return self.objects

    @property
    def instance_graph(self) -> ObjectGraph:
        """Compatibility view; new code should use ``object_graph``."""

        return self.object_graph


def load_project(root: str | Path) -> LoadedProject:
    project_root = Path(root).resolve()
    manifest_path = project_root / MANIFEST_NAME
    if not manifest_path.is_file():
        raise ProjectError(f"project manifest not found: {manifest_path}")
    try:
        raw_manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
        manifest = ProjectManifest.model_validate(raw_manifest)
    except (yaml.YAMLError, ValidationError, OSError) as exc:
        raise ProjectError(f"invalid project manifest {manifest_path}: {exc}") from exc

    plugin = load_domain(manifest.domain, project_root)
    translations = load_project_translations(
        project_root,
        manifest.metadata,
        plugin,
    )
    for component_id, component_path in manifest.content.components.items():
        _local_path(
            project_root,
            component_path,
            f"template component {component_id!r}",
        )
    classes = {
        class_id: describe_class(
            class_id,
            class_type,
            label=(
                translations.model_label(class_id)
                if translations is not None
                else plugin.label_for_class(class_id)
            ),
            field_labels=(
                translations.models[class_id].fields
                if translations is not None
                else None
            ),
        )
        for class_id, class_type in plugin.classes.items()
    }
    datasets = _load_datasets(project_root, manifest, plugin)
    project_materials(project_root, manifest.content, datasets, plugin.material_projectors)
    exports = _load_exports(project_root, manifest)
    connector_runs: dict[str, ConnectorRun] = {}
    record_sequences: dict[str, JsonRecordSequence] = {}
    ingestion_diagnostics: list[IngestionDiagnostic] = []
    records: dict[str, JsonRecord] = {}
    record_source_fingerprints: dict[
        str, tuple[tuple[str, str], ...]
    ] = {}
    record_connector_runs: dict[str, str] = {}
    objects: dict[str, Object] = {}
    incremental_executions: list[IncrementalExecution] = []

    # Coverage is a project-level Ingestion contract. A successful Connector in
    # the same Dataset must never hide a newly added, unbound Source.
    from atomdocs.runner import coverage_diagnostics, source_coverage

    ingestion_diagnostics.extend(
        coverage_diagnostics(source_coverage(manifest))
    )

    for connector_id, spec in manifest.connectors.items():
        connector = plugin.connectors.get(spec.handler)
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
            record_sequences[connector_id] = sequence
            ingestion_diagnostics.append(diagnostic)
            continue
        dataset = datasets[spec.dataset]
        connector_dataset = (
            Dataset(
                dataset.id,
                tuple(dataset.source(source_id) for source_id in spec.sources),
            )
            if spec.sources
            else dataset
        )
        run, execution = run_connector_incremental(
            project_root=project_root,
            connector_id=connector_id,
            dataset=connector_dataset,
            handler=spec.handler,
            connector=connector,
            implementation_dependencies=plugin.connector_dependencies.get(spec.handler, ()),
            configuration=spec.model_dump(mode="json"),
            run=lambda connector_id=connector_id,
            handler=spec.handler,
            connector=connector,
            connector_dataset=connector_dataset: _run_connector(
                connector_id,
                handler,
                connector,
                connector_dataset,
            ),
        )
        incremental_executions.append(execution)
        accepted: list[JsonRecord] = []
        diagnostics = list(run.diagnostics)
        for record in run.sequence.records:
            if record.id in records or record.id in manifest.records:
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
            source_diagnostic = _source_ref_diagnostic(
                connector_id,
                dataset,
                record,
            )
            if source_diagnostic is not None:
                diagnostics.append(source_diagnostic)
                continue
            records[record.id] = record
            record_connector_runs[record.id] = connector_id
            accepted.append(record)
            source_fingerprints = {
                source.id: source.fingerprint
                for source in dataset.sources
            }
            record_source_fingerprints[record.id] = tuple(
                (source_ref, source_fingerprints[source_ref])
                for source_ref in record.source_refs
            )
        sequence = JsonRecordSequence.create(connector_id, accepted)
        record_sequences[connector_id] = sequence
        status = (
            "partial"
            if diagnostics and accepted
            else "failed"
            if diagnostics
            else "extracted"
        )
        selected_run = replace(
            run,
            sequence=sequence,
            status=status,
            diagnostics=tuple(diagnostics),
        )
        connector_runs[connector_id] = selected_run
        ingestion_diagnostics.extend(diagnostics)

    manifest_records: list[JsonRecord] = []
    for record_id, spec in manifest.records.items():
        model_id = spec.model or record_id
        payload, source_fingerprints = _load_record_payload(
            project_root,
            record_id,
            spec,
        )
        records[record_id] = JsonRecord(
            id=record_id,
            class_id=model_id,
            payload=payload,
            source_refs=tuple(source_id for source_id, _ in source_fingerprints),
        )
        record_connector_runs[record_id] = "manifest-records"
        manifest_records.append(records[record_id])
        record_source_fingerprints[record_id] = source_fingerprints
    if manifest_records:
        record_sequences["manifest-records"] = JsonRecordSequence.create(
            "manifest-records",
            manifest_records,
        )

    (
        objects,
        selected_data_diagnostics,
        object_graph,
        data_execution,
    ) = materialize_records_incremental(
        project_root=project_root,
        records=records,
        classes=classes,
        source_fingerprints=record_source_fingerprints,
        connector_runs=record_connector_runs,
        domain_id=plugin.id,
    )
    incremental_executions.append(data_execution)
    data_diagnostics = list(selected_data_diagnostics)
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
    try:
        asset_index = build_asset_index(project_root, manifest, plugin)
    except ValueError as exc:
        raise ProjectError(f"[QG-PROJECT-ASSETS] {exc}") from exc
    loaded = LoadedProject(
        root=project_root,
        manifest=manifest,
        plugin=plugin,
        translations=translations,
        classes=classes,
        datasets=datasets,
        connector_runs=connector_runs,
        record_sequences=record_sequences,
        records=records,
        objects=objects,
        object_graph=object_graph,
        derivations=derivations,
        asset_index=asset_index,
        exports=exports,
        ingestion_diagnostics=tuple(ingestion_diagnostics),
        data_diagnostics=tuple(data_diagnostics),
        incremental_executions=tuple(incremental_executions),
    )
    if loaded.ingestion_diagnostics:
        first = loaded.ingestion_diagnostics[0]
        error = IngestionError(
            f"[{first.code}] {first.message}",
            subject=first.subject,
        )
        error.partial_project = loaded
        raise error
    if loaded.data_diagnostics:
        first = loaded.data_diagnostics[0]
        error = RecordError(
            f"[{first.code}] {first.message}",
            subject=first.subject,
        )
        error.partial_project = loaded
        raise error
    return loaded


def _load_exports(
    project_root: Path,
    manifest: ProjectManifest,
) -> dict[str, ProjectExport]:
    exports: dict[str, ProjectExport] = {}
    for export_id, spec in manifest.exports.items():
        path = _local_path(
            project_root,
            spec.source,
            f"project export {export_id!r}",
        )
        try:
            content = path.read_bytes()
            if spec.media_type == "application/json":
                document = json.loads(content)
            else:
                document = yaml.safe_load(content)
        except (OSError, json.JSONDecodeError, yaml.YAMLError) as exc:
            raise ProjectError(
                f"invalid project export {export_id!r} from {spec.source}: {exc}"
            ) from exc
        if not isinstance(document, dict):
            raise ProjectError(
                f"project export {export_id!r} must contain a structured Object"
            )
        exports[export_id] = ProjectExport(
            id=export_id,
            kind=spec.kind,
            version=spec.version,
            source=spec.source.as_posix(),
            media_type=spec.media_type,
            document=document,
            fingerprint=fingerprint_bytes(content),
        )
    return exports


def _load_datasets(
    project_root: Path,
    manifest: ProjectManifest,
    plugin: DomainPlugin,
) -> dict[str, Dataset]:
    datasets: dict[str, Dataset] = {}
    for dataset_id, spec in manifest.datasets.items():
        sources = []
        for source_id, source_spec in spec.sources.items():
            if isinstance(source_spec, FileSourceSpec):
                path = _local_path(
                    project_root,
                    source_spec.path,
                    f"source {source_id!r} in dataset {dataset_id!r}",
                )
                sources.append(
                    file_source(
                        source_id,
                        path,
                        media_type=source_spec.media_type,
                        version=source_spec.version,
                        provenance=(
                            source_spec.provenance.model_dump(mode="json")
                            if source_spec.provenance is not None
                            else None
                        ),
                    )
                )
                if (
                    source_spec.provenance is not None
                    and sources[-1].fingerprint
                    != source_spec.provenance.revisions[-1].fingerprint
                ):
                    raise ProjectError(
                        f"source {source_id!r} in dataset {dataset_id!r} "
                        "does not match its latest declared revision"
                    )
            elif isinstance(source_spec, ArtifactSourceSpec):
                sources.append(
                    _artifact_source(
                        project_root,
                        dataset_id,
                        source_id,
                        source_spec,
                    )
                )
            elif isinstance(source_spec, VirtualSourceSpec):
                sources.append(
                    _virtual_source(
                        dataset_id,
                        source_id,
                        source_spec,
                        plugin,
                    )
                )
            else:
                raise ProjectError(
                    f"unsupported Source specification for {source_id!r}"
                )
        datasets[dataset_id] = Dataset(dataset_id, tuple(sources))
    return datasets


def _virtual_source(
    dataset_id: str,
    source_id: str,
    spec: VirtualSourceSpec,
    plugin: DomainPlugin,
) -> Source:
    adapter = plugin.source_adapters.get(spec.adapter)
    if adapter is None:
        raise IngestionError(
            f"[QG-INGESTION-SOURCE] virtual source {source_id!r} in "
            f"dataset {dataset_id!r} selects unknown adapter {spec.adapter!r}"
        )
    request = VirtualSourceRequest(
        id=source_id,
        uri=spec.uri,
        media_type=spec.media_type,
        capabilities=spec.capabilities,
        parameters=spec.parameters,
        version=spec.version,
        volatile=spec.volatile,
        provider=spec.provider,
    )
    try:
        reader = adapter(request)
    except Exception as exc:
        raise IngestionError(
            f"[QG-INGESTION-SOURCE] virtual source adapter {spec.adapter!r} "
            f"failed for {source_id!r}: {exc}"
        ) from exc
    if not isinstance(reader, SourceReader):
        raise IngestionError(
            f"[QG-INGESTION-SOURCE] adapter {spec.adapter!r} did not return "
            "a SourceReader"
        )
    metadata = reader.metadata
    if metadata.id != source_id or metadata.uri != spec.uri:
        raise IngestionError(
            f"[QG-INGESTION-SOURCE] adapter {spec.adapter!r} changed Source "
            "identity or uri"
        )
    missing_capabilities = spec.capabilities - metadata.capabilities
    if missing_capabilities:
        raise IngestionError(
            f"[QG-INGESTION-SOURCE] adapter {spec.adapter!r} does not provide "
            f"declared capabilities: {sorted(missing_capabilities)}"
        )
    if (
        metadata.volatile != spec.volatile
        or metadata.version != spec.version
    ):
        raise IngestionError(
            f"[QG-INGESTION-SOURCE] adapter {spec.adapter!r} changed Source "
            "version or volatile status"
        )
    if (
        metadata.provider != spec.provider
        or dict(metadata.parameters) != spec.parameters
    ):
        raise IngestionError(
            f"[QG-INGESTION-SOURCE] adapter {spec.adapter!r} changed "
            "reviewable provider or parameters"
        )
    if not metadata.fingerprint.startswith("sha256:"):
        raise IngestionError(
            f"[QG-INGESTION-SOURCE] adapter {spec.adapter!r} returned an "
            "invalid Source fingerprint"
        )
    return Source(source_id, reader)


def _artifact_source(
    project_root: Path,
    dataset_id: str,
    source_id: str,
    spec: ArtifactSourceSpec,
) -> Source:
    path = _local_path(
        project_root,
        spec.path,
        f"artifact source {source_id!r} in dataset {dataset_id!r}",
    )
    evidence = _local_path(
        project_root,
        spec.evidence,
        f"artifact evidence {source_id!r} in dataset {dataset_id!r}",
    )
    try:
        manifest = json.loads(evidence.read_text(encoding="utf-8"))
        artifacts = manifest["artifacts"]
        selected = next(
            item
            for item in artifacts
            if item.get("profile_id") == spec.profile
        )
    except (OSError, json.JSONDecodeError, KeyError, StopIteration, TypeError) as exc:
        raise IngestionError(
            f"[QG-INGESTION-ARTIFACT] artifact evidence does not describe "
            f"profile {spec.profile!r}: {evidence}"
        ) from exc
    actual_fingerprint = fingerprint_bytes(path.read_bytes())
    if selected.get("fingerprint") != actual_fingerprint:
        raise IngestionError(
            f"[QG-INGESTION-ARTIFACT] artifact source {source_id!r} does not "
            "match evidence fingerprint"
        )
    return file_source(
        source_id,
        path,
        media_type=spec.media_type or selected.get("media_type"),
        provenance={
            "kind": "artifact",
            "profile_id": spec.profile,
            "build_fingerprint": manifest.get("build_fingerprint"),
            "bundle_fingerprint": manifest.get("bundle_fingerprint"),
            "evidence": str(spec.evidence),
        },
    )


def _run_connector(
    connector_id: str,
    handler: str,
    connector: Any,
    dataset: Dataset,
) -> ConnectorRun:
    records: list[JsonRecord] = []
    diagnostics: list[IngestionDiagnostic] = []
    try:
        output = connector(ConnectorInput(dataset))
        if isinstance(output, (str, bytes, dict)) or not isinstance(
            output, Iterable
        ):
            raise TypeError("connector output must be an iterable of JSON objects")
        iterator = iter(output)
        index = 0
        while True:
            try:
                item = next(iterator)
            except StopIteration:
                break
            except Exception as exc:
                diagnostics.append(
                    IngestionDiagnostic(
                        code="QG-INGESTION-CONNECTOR",
                        subject=connector_id,
                        phase="extract",
                        message=str(exc),
                    )
                )
                break
            index += 1
            try:
                records.append(JsonRecord.model_validate(item))
            except (ValidationError, TypeError, ValueError) as exc:
                diagnostics.append(
                    IngestionDiagnostic(
                        code="QG-INGESTION-ENVELOPE",
                        subject=connector_id,
                        phase="envelope",
                        message=f"output item {index} is invalid: {exc}",
                        record_id=(
                            str(item.get("id"))
                            if isinstance(item, dict) and item.get("id")
                            else None
                        ),
                    )
                )
    except (ValidationError, TypeError, ValueError, OSError) as exc:
        diagnostics.append(
            IngestionDiagnostic(
                code="QG-INGESTION-CONNECTOR",
                subject=connector_id,
                phase="extract",
                message=str(exc),
            )
        )
    except Exception as exc:
        diagnostics.append(
            IngestionDiagnostic(
                code="QG-INGESTION-CONNECTOR",
                subject=connector_id,
                phase="extract",
                message=str(exc),
            )
        )
    sequence = JsonRecordSequence.create(connector_id, records)
    return ConnectorRun(
        id=connector_id,
        dataset_id=dataset.id,
        handler=handler,
        sequence=sequence,
        status=(
            "partial"
            if diagnostics and records
            else "failed"
            if diagnostics
            else "extracted"
        ),
        source_fingerprints=tuple(
            (source.id, source.fingerprint)
            for source in dataset.sources
        ),
        diagnostics=tuple(diagnostics),
    )


def _source_ref_diagnostic(
    connector_id: str,
    dataset: Dataset,
    record: JsonRecord,
) -> IngestionDiagnostic | None:
    source_ids = {source.id for source in dataset.sources}
    unknown = set(record.source_refs) - source_ids
    if unknown:
        return IngestionDiagnostic(
            code="QG-INGESTION-RECORD",
            subject=connector_id,
            phase="provenance",
            message=(
                f"record {record.id!r} references unknown dataset sources: "
                f"{', '.join(sorted(unknown))}"
            ),
            record_id=record.id,
        )
    return None


def _load_record_payload(
    project_root: Path,
    record_id: str,
    spec: RecordSpec,
) -> tuple[Any, tuple[tuple[str, str], ...]]:
    record_path = _local_path(
        project_root,
        spec.file,
        f"record {record_id!r}",
    )
    try:
        payload = yaml.safe_load(record_path.read_text(encoding="utf-8"))
        source_fingerprints = (
            ("record", fingerprint_bytes(record_path.read_bytes())),
        )
    except (yaml.YAMLError, OSError) as exc:
        raise RecordError(
            f"[QG-DATA-RECORD] cannot load record {record_id!r} "
            f"from {record_path}: {exc}"
        ) from exc
    return payload, source_fingerprints


def _local_path(root: Path, value: Path, label: str) -> Path:
    path = (root / value).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ProjectError(f"{label} escapes the local project: {value}") from exc
    if not path.is_file():
        raise ProjectError(f"{label} not found: {path}")
    return path
