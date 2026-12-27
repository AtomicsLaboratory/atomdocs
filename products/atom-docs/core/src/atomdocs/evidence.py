"""Deterministic build-level evidence bundles."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atomdocs.content import origin_value
from atomdocs.fingerprints import fingerprint_value

if TYPE_CHECKING:
    from atomdocs.build import BuildResult


@dataclass(frozen=True, slots=True)
class BundledArtifact:
    profile_id: str
    target_format: str
    path: Path
    relative_path: str
    fingerprint: str
    media_type: str


@dataclass(frozen=True, slots=True)
class BuildEvidenceBundle:
    root: Path
    manifest_path: Path
    provenance_path: Path
    diagnostics_path: Path
    build_fingerprint: str
    fingerprint: str
    artifacts: tuple[BundledArtifact, ...]


def write_build_evidence(result: "BuildResult") -> BuildEvidenceBundle:
    provenance = _provenance(result)
    diagnostics = _diagnostics(result)
    artifact_descriptors = [
        {
            "profile_id": profile_id,
            "target_format": artifact.target_format,
            "filename": artifact.path.name,
            "fingerprint": artifact.fingerprint,
            "media_type": _media_type(artifact.target_format),
            "content_fingerprint": artifact.content_fingerprint,
            "lowering_fingerprint": artifact.lowering_fingerprint,
        }
        for profile_id, artifact in sorted(result.artifacts.items())
    ]
    build_fingerprint = fingerprint_value(
        {
            "provenance": provenance,
            "diagnostics": diagnostics,
            "artifacts": artifact_descriptors,
        }
    )
    bundle_fingerprint = fingerprint_value(
        {
            "schema_version": "1",
            "build_fingerprint": build_fingerprint,
            "artifact_fingerprints": [
                item["fingerprint"] for item in artifact_descriptors
            ],
        }
    )
    root = (
        result.project.root
        / ".atomdocs"
        / "builds"
        / bundle_fingerprint.removeprefix("sha256:")
    )
    artifacts: list[BundledArtifact] = []
    manifest_artifacts: list[dict[str, Any]] = []
    for descriptor in artifact_descriptors:
        profile_id = descriptor["profile_id"]
        source = result.artifacts[profile_id].path
        relative = Path("artifacts") / profile_id / source.name
        destination = root / relative
        _atomic_copy(source, destination)
        bundled = BundledArtifact(
            profile_id=profile_id,
            target_format=descriptor["target_format"],
            path=destination,
            relative_path=relative.as_posix(),
            fingerprint=descriptor["fingerprint"],
            media_type=_media_type(descriptor["target_format"]),
        )
        artifacts.append(bundled)
        manifest_artifacts.append(
            {
                "profile_id": bundled.profile_id,
                "target_format": bundled.target_format,
                "path": bundled.relative_path,
                "fingerprint": bundled.fingerprint,
                "media_type": bundled.media_type,
                "lowering_fingerprint": descriptor["lowering_fingerprint"],
            }
        )
    manifest = {
        "schema_version": "1",
        "asset_index": {
            "fingerprint": result.project.asset_index.fingerprint,
            "assets": [
                {
                    "id": asset.id,
                    "kind": asset.kind,
                    "logical_id": asset.logical_id,
                    "source": asset.source,
                    "provider": asset.provider,
                    "version": asset.version,
                    "fingerprint": asset.fingerprint,
                    "editable": asset.editable,
                    "status": asset.status,
                    "depends_on": asset.depends_on,
                    "used_by": asset.used_by,
                }
                for asset in result.project.asset_index.assets
            ],
        },
        "build_fingerprint": build_fingerprint,
        "bundle_fingerprint": bundle_fingerprint,
        "artifacts": manifest_artifacts,
        "provenance": "provenance.json",
        "diagnostics": "diagnostics.json",
    }
    manifest_path = root / "manifest.json"
    provenance_path = root / "provenance.json"
    diagnostics_path = root / "diagnostics.json"
    _atomic_json(provenance_path, provenance)
    _atomic_json(diagnostics_path, diagnostics)
    _atomic_json(manifest_path, manifest)
    return BuildEvidenceBundle(
        root=root,
        manifest_path=manifest_path,
        provenance_path=provenance_path,
        diagnostics_path=diagnostics_path,
        build_fingerprint=build_fingerprint,
        fingerprint=bundle_fingerprint,
        artifacts=tuple(artifacts),
    )


def _provenance(result: "BuildResult") -> dict[str, Any]:
    return {
        "schema_version": "1",
        "exports": [
            {
                "id": export.id,
                "kind": export.kind,
                "version": export.version,
                "source": export.source,
                "media_type": export.media_type,
                "fingerprint": export.fingerprint,
            }
            for export in sorted(
                result.project.exports.values(),
                key=lambda item: item.id,
            )
        ],
        "sources": [
            {
                "dataset_id": dataset.id,
                "source_id": source.id,
                "uri": source.uri,
                "media_type": source.media_type,
                "capabilities": sorted(source.capabilities),
                "fingerprint": source.fingerprint,
                "version": source.metadata.version,
                "volatile": source.volatile,
                "provider": source.metadata.provider,
                "parameters": dict(source.metadata.parameters),
                "provenance": dict(source.metadata.provenance),
            }
            for dataset in result.project.datasets.values()
            for source in dataset.sources
        ],
        "ingestion_runs": [
            {
                "id": run.id,
                "dataset_id": run.dataset_id,
                "handler": run.handler,
                "status": run.status,
                "source_fingerprints": dict(run.source_fingerprints),
                "output_fingerprint": run.output_fingerprint,
                "record_ids": run.record_ids,
            }
            for run in result.project.connector_runs.values()
        ],
        "records": [
            {
                "id": record.id,
                "class_id": record.class_id,
                "source_refs": record.source_refs,
                "source_locators": record.source_locators,
                "field_origins": {
                    field_id: [
                        origin.model_dump(mode="json") for origin in origins
                    ]
                    for field_id, origins in record.field_origins.items()
                },
            }
            for record in result.project.records.values()
        ],
        "classes": [
            {
                "id": class_.id,
                "label": class_.label,
                "fingerprint": class_.fingerprint,
                "fields": [
                    {
                        "id": field.id,
                        "label": field.label,
                        "kind": field.kind,
                        "annotation": field.annotation,
                        "relation_kind": field.relation_kind,
                        "target_class": field.target_class,
                        "derivation": (
                            field.derivation.as_dict()
                            if field.derivation is not None
                            else None
                        ),
                        "fingerprint": field.fingerprint,
                    }
                    for field in class_.fields
                ],
            }
            for class_ in result.project.classes.values()
        ],
        "objects": [
            {
                "id": object_.id,
                "class_id": object_.class_.id,
                "record_id": object_.record_id,
                "connector_run_id": object_.connector_run_id,
                "fingerprint": object_.fingerprint,
                "source_refs": object_.source_refs,
                "source_locators": object_.source_locators,
                "source_fingerprints": dict(object_.source_fingerprints),
            }
            for object_ in result.project.objects.values()
        ],
        "properties": [
            property_.as_dict()
            for object_ in result.project.objects.values()
            for property_ in object_.properties
        ],
        "derivations": [
            derivation.as_dict()
            for derivation in result.project.derivations.values()
        ],
        "object_graph": {
            "fingerprint": result.project.object_graph.fingerprint,
            "nodes": result.project.object_graph.node_ids,
            "relations": [
                {
                    "source_object": relation.source_object_id,
                    "field": relation.field_id,
                    "target_object": relation.target_object_id,
                    "kind": relation.kind,
                }
                for relation in result.project.object_graph.relations
            ],
        },
        "content": {
            "selected_draft_id": result.selected_draft_id,
            "template_id": result.template.id,
            "template_version": result.template.version,
            "fingerprint": result.content.fingerprint,
            "slot_bindings": [
                {
                    "slot_id": binding.slot_id,
                    "value_kind": binding.value_kind,
                    "provider_kind": binding.provider_kind,
                    "provider_id": binding.provider_id,
                    "provider_fingerprint": (
                        binding.provider_fingerprint
                    ),
                    "property_id": binding.property_id,
                }
                for binding in result.content.slot_bindings
            ],
            "block_origins": [
                {
                    "consumer_block_id": block.id,
                    **(origin_value(block.origin) or {}),
                }
                for block in result.content.blocks
                if block.origin is not None
            ],
            "references": [
                {
                    "block_id": block.id,
                    "text": reference.text,
                    "target": reference.target,
                    "kind": reference.kind,
                    "path": reference.path,
                    "start": reference.start,
                    "end": reference.end,
                    "target_kind": reference.target_kind,
                    "target_id": reference.target_id,
                    "target_fingerprint": reference.target_fingerprint,
                    "lineage": dict(reference.lineage),
                }
                for block in result.content.blocks
                for reference in block.references
            ],
            "generation_results": [
                {
                    "block_id": item.block_id,
                    "generator_id": item.generator_id,
                    "generator_handler": item.generator_handler,
                    "generator_kind": item.generator_kind,
                    "generator_version": item.generator_version,
                    "provider_id": item.provider_id,
                    "model": item.model,
                    "request_fingerprint": item.request_fingerprint,
                    "instruction_fingerprint": item.instruction_fingerprint,
                    "parameter_fingerprint": item.parameter_fingerprint,
                    "scope_fingerprint": item.scope.fingerprint,
                    "output_fingerprint": item.output_fingerprint,
                    "review_status": item.review_status,
                    "usage": item.usage,
                    "cost": item.cost,
                    "fingerprint": item.fingerprint,
                    "evidence": [
                        {
                            "output": binding.output,
                            "object_id": binding.object_id,
                            "object_fingerprint": binding.object_fingerprint,
                            "rationale": binding.rationale,
                            "field_id": binding.field_id,
                            "source_locator": binding.source_locator,
                        }
                        for binding in item.evidence
                    ],
                }
                for item in result.content.generation_results
            ],
        },
        "publication": {
            "channel_id": result.selected_channel_id,
            "profile_ids": list(result.selected_profile_ids),
        },
        "channels": [
            {
                "id": channel.id,
                "version": channel.version,
                "presentation_ids": channel.presentation_ids,
                "default_presentation_id": channel.default_presentation_id,
                "constraints": dict(channel.constraints),
                "fingerprint": channel.fingerprint,
                "artifact_fingerprints": {
                    profile_id: result.artifacts[profile_id].fingerprint
                    for profile_id in channel.presentation_ids
                    if profile_id in result.artifacts
                },
            }
            for channel in result.channels.values()
        ],
        "presentations": [
            {
                "profile_id": profile_id,
                "lowering_fingerprint": lowering.fingerprint,
                "target_fingerprint": result.targets[profile_id].fingerprint,
                "artifact_fingerprint": result.artifacts[profile_id].fingerprint,
            }
            for profile_id, lowering in sorted(result.lowerings.items())
        ],
    }


def _diagnostics(result: "BuildResult") -> dict[str, Any]:
    return {
        "schema_version": "1",
        "ingestion": [
            item.as_dict() for item in result.project.ingestion_diagnostics
        ],
        "data": [
            item.as_dict() for item in result.project.data_diagnostics
        ],
        "policy": [
            item.as_dict() for item in result.policy.diagnostics
        ],
        "analysis": [
            item.as_dict() for item in result.analysis.diagnostics
        ],
        "analysis_fingerprint": result.analysis.fingerprint,
        "quality_gates": [
            {
                "id": item.id,
                "layer": item.layer,
                "subject": item.subject,
                "passed": item.passed,
            }
            for item in result.quality.results
        ],
    }


def _media_type(target_format: str) -> str:
    return {
        "markdown": "text/markdown",
        "docx": (
            "application/vnd.openxmlformats-officedocument."
            "wordprocessingml.document"
        ),
        "html": "text/html",
        "pdf": "application/pdf",
        "pptx": (
            "application/vnd.openxmlformats-officedocument."
            "presentationml.presentation"
        ),
    }.get(target_format, "application/octet-stream")


def _atomic_json(path: Path, value: Any) -> None:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
        default=str,
    ).encode("utf-8")
    _atomic_bytes(path, payload + b"\n")


def _atomic_copy(source: Path, destination: Path) -> None:
    _atomic_bytes(destination, source.read_bytes())


def _atomic_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        dir=path.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(payload)
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
