"""Stable JSON codec for persisted Content Block Graph artifacts."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from atomdocs.content_models import (
    Block,
    BlockGraph,
    BlockOrigin,
    Content,
    MaterialOrigin,
    Resource,
    SlotBinding,
)
from atomdocs.content_references import Reference
from atomdocs.generation import (
    EvidenceBinding,
    GenerationInput,
    GenerationResult,
    GenerationScope,
)

CONTENT_ARTIFACT_SCHEMA_VERSION = "1"


def content_artifact_document(content: Content, project_root: Path) -> dict[str, Any]:
    root = project_root.resolve()
    return {
        "schema_version": CONTENT_ARTIFACT_SCHEMA_VERSION,
        "template_id": content.template_id,
        "template_version": content.template_version,
        "fingerprint": content.fingerprint,
        "slot_bindings": [
            {
                "slot_id": item.slot_id,
                "provider_kind": item.provider_kind,
                "provider_id": item.provider_id,
                "provider_fingerprint": item.provider_fingerprint,
                "value_kind": item.value_kind,
                "property_id": item.property_id,
            }
            for item in content.slot_bindings
        ],
        "resources": [
            {
                "id": item.id,
                "media_type": item.media_type,
                "path": _portable_path(item.path, root),
                "fingerprint": item.fingerprint,
                "source": item.source,
            }
            for item in content.resources
        ],
        "generation_results": [
            _generation_result_document(item) for item in content.generation_results
        ],
        "graph": {
            "root_id": content.graph.root_id,
            "nodes": [_block_document(item) for item in content.graph.nodes],
        },
    }


def content_from_artifact(document: dict[str, Any], project_root: Path) -> Content:
    if document.get("schema_version") != CONTENT_ARTIFACT_SCHEMA_VERSION:
        raise ValueError("unsupported Content Artifact schema")
    raw_bindings = _list(document.get("slot_bindings"), "Slot Bindings")
    raw_resources = _list(document.get("resources"), "Resources")
    raw_results = _list(document.get("generation_results"), "Generation Results")
    graph = _object(document.get("graph"), "Graph")
    raw_nodes = _list(graph.get("nodes"), "Graph nodes")
    content = Content(
        template_id=_text(document, "template_id"),
        template_version=_fingerprint(document, "template_version"),
        slot_bindings=tuple(_slot_binding(item) for item in raw_bindings),
        resources=tuple(_resource(item, project_root) for item in raw_resources),
        generation_results=tuple(_generation_result(item) for item in raw_results),
        graph=BlockGraph(
            _text(graph, "root_id"),
            tuple(_block(item) for item in raw_nodes),
        ),
        fingerprint=_fingerprint(document, "fingerprint"),
    )
    return content


def _block_document(block: Block) -> dict[str, Any]:
    return {
        "id": block.id,
        "definition_id": block.definition_id,
        "kind": block.kind,
        "parent_id": block.parent_id,
        "order": block.order,
        "binding_ids": block.binding_ids,
        "role": block.role,
        "text": block.text,
        "language": block.language,
        "depth": block.depth,
        "items": block.items,
        "rows": block.rows,
        "alt_text": block.alt_text,
        "resource_id": block.resource_id,
        "references": [
            {
                "text": item.text,
                "target": item.target,
                "kind": item.kind,
                "path": item.path,
                "start": item.start,
                "end": item.end,
                "target_kind": item.target_kind,
                "target_id": item.target_id,
                "target_fingerprint": item.target_fingerprint,
                "lineage": item.lineage,
            }
            for item in block.references
        ],
        "origin": _origin_document(block.origin),
    }


def _block(raw: Any) -> Block:
    document = _object(raw, "Block")
    kind = _text(document, "kind")
    if kind not in {
        "document",
        "heading",
        "paragraph",
        "code",
        "unordered_list",
        "ordered_list",
        "table",
        "media",
    }:
        raise ValueError("Content Artifact Block kind is invalid")
    rows = _sequence(document.get("rows", ()), "Block rows")
    return Block(
        id=_text(document, "id"),
        definition_id=_text(document, "definition_id"),
        kind=kind,  # type: ignore[arg-type]
        parent_id=_optional_text(document.get("parent_id")),
        order=int(document.get("order", 0)),
        binding_ids=tuple(
            str(item)
            for item in _sequence(document.get("binding_ids", ()), "Block bindings")
        ),
        role=_optional_text(document.get("role")),
        text=str(document.get("text", "")),
        language=str(document.get("language", "")),
        depth=int(document.get("depth", 0)),
        items=tuple(
            str(item)
            for item in _sequence(document.get("items", ()), "Block items")
        ),
        rows=tuple(tuple(str(cell) for cell in _sequence(row, "Block row")) for row in rows),
        alt_text=str(document.get("alt_text", "")),
        resource_id=_optional_text(document.get("resource_id")),
        references=tuple(
            _reference(item)
            for item in _list(document.get("references", []), "Block references")
        ),
        origin=_origin(document.get("origin")),
    )


def _slot_binding(raw: Any) -> SlotBinding:
    document = _object(raw, "Slot Binding")
    provider_kind = _text(document, "provider_kind")
    value_kind = _text(document, "value_kind")
    if provider_kind not in {"object", "diagnostic-instances"}:
        raise ValueError("Content Artifact Slot provider kind is invalid")
    if value_kind not in {
        "object",
        "diagnostic_set",
        "scalar",
        "rich_text",
        "entity_reference",
        "table_model",
        "chart_specification",
        "image",
        "block",
        "block_sequence",
    }:
        raise ValueError("Content Artifact Slot value kind is invalid")
    return SlotBinding(
        slot_id=_text(document, "slot_id"),
        provider_kind=provider_kind,  # type: ignore[arg-type]
        provider_id=_text(document, "provider_id"),
        provider_fingerprint=_fingerprint(document, "provider_fingerprint"),
        value_kind=value_kind,  # type: ignore[arg-type]
        property_id=_optional_text(document.get("property_id")),
    )


def _resource(raw: Any, project_root: Path) -> Resource:
    document = _object(raw, "Resource")
    path = Path(_text(document, "path"))
    selected = path if path.is_absolute() else project_root.resolve() / path
    return Resource(
        id=_text(document, "id"),
        media_type=_text(document, "media_type"),
        path=selected,
        fingerprint=_fingerprint(document, "fingerprint"),
        source=_text(document, "source"),
    )


def _reference(raw: Any) -> Reference:
    document = _object(raw, "Reference")
    kind = _text(document, "kind")
    target_kind = document.get("target_kind")
    if kind not in {"wiki", "reverse-wiki"}:
        raise ValueError("Content Artifact Reference kind is invalid")
    if target_kind is not None and target_kind not in {
        "document",
        "domain",
        "class",
        "field",
        "object",
        "property",
        "projection",
    }:
        raise ValueError("Content Artifact Reference target kind is invalid")
    lineage = _sequence(document.get("lineage", ()), "Reference lineage")
    lineage_pairs = tuple(
        _sequence(item, "Reference lineage pair") for item in lineage
    )
    if any(len(pair) != 2 for pair in lineage_pairs):
        raise ValueError("Reference lineage pair must contain two values")
    return Reference(
        text=_text(document, "text"),
        target=_text(document, "target"),
        kind=kind,  # type: ignore[arg-type]
        path=_text(document, "path"),
        start=int(document.get("start", 0)),
        end=int(document.get("end", 0)),
        target_kind=target_kind,  # type: ignore[arg-type]
        target_id=_optional_text(document.get("target_id")),
        target_fingerprint=_optional_text(document.get("target_fingerprint")),
        lineage=tuple(
            (str(pair[0]), str(pair[1]))
            for pair in lineage_pairs
        ),
    )


def _origin_document(origin: BlockOrigin | MaterialOrigin | None) -> dict[str, Any] | None:
    if isinstance(origin, BlockOrigin):
        return {
            "kind": "block",
            "draft_id": origin.draft_id,
            "block_id": origin.block_id,
            "content_fingerprint": origin.content_fingerprint,
        }
    if isinstance(origin, MaterialOrigin):
        return {
            "kind": "material",
            "material_id": origin.material_id,
            "fragment_id": origin.fragment_id,
            "source_locator": origin.source_locator,
            "source_fingerprint": origin.source_fingerprint,
            "content_fingerprint": origin.content_fingerprint,
            "fingerprint": origin.fingerprint,
            "projection": origin.projection,
        }
    return None


def _origin(raw: Any) -> BlockOrigin | MaterialOrigin | None:
    if raw is None:
        return None
    document = _object(raw, "Block Origin")
    kind = _text(document, "kind")
    if kind == "block":
        return BlockOrigin(
            draft_id=_text(document, "draft_id"),
            block_id=_text(document, "block_id"),
            content_fingerprint=_fingerprint(document, "content_fingerprint"),
        )
    if kind == "material":
        return MaterialOrigin(
            material_id=_text(document, "material_id"),
            fragment_id=_text(document, "fragment_id"),
            source_locator=_text(document, "source_locator"),
            source_fingerprint=_fingerprint(document, "source_fingerprint"),
            content_fingerprint=_fingerprint(document, "content_fingerprint"),
            fingerprint=_fingerprint(document, "fingerprint"),
            projection=_optional_text(document.get("projection")),
        )
    raise ValueError("Content Artifact Origin kind is invalid")


def _generation_result_document(result: GenerationResult) -> dict[str, Any]:
    return {
        "block_id": result.block_id,
        "generator_id": result.generator_id,
        "generator_handler": result.generator_handler,
        "generator_version": result.generator_version,
        "instruction_fingerprint": result.instruction_fingerprint,
        "parameter_fingerprint": result.parameter_fingerprint,
        "scope": {
            "slot_ids": result.scope.slot_ids,
            "block_ids": result.scope.block_ids,
            "resource_ids": result.scope.resource_ids,
            "diagnostic_ids": result.scope.diagnostic_ids,
            "inputs": [
                {
                    "id": item.id,
                    "kind": item.kind,
                    "value": _typed_value_document(item.value),
                    "fingerprint": item.fingerprint,
                    "source_ids": item.source_ids,
                }
                for item in result.scope.inputs
            ],
            "fingerprint": result.scope.fingerprint,
        },
        "value": result.value,
        "output_fingerprint": result.output_fingerprint,
        "evidence": [
            {
                "output": item.output,
                "object_id": item.object_id,
                "object_fingerprint": item.object_fingerprint,
                "rationale": item.rationale,
                "field_id": item.field_id,
                "source_locator": item.source_locator,
            }
            for item in result.evidence
        ],
        "review_status": result.review_status,
        "fingerprint": result.fingerprint,
        "generator_kind": result.generator_kind,
        "provider_id": result.provider_id,
        "model": result.model,
        "request_fingerprint": result.request_fingerprint,
        "usage": result.usage,
        "cost": result.cost,
    }


def _generation_result(raw: Any) -> GenerationResult:
    document = _object(raw, "Generation Result")
    raw_scope = _object(document.get("scope"), "Generation Scope")
    scope = GenerationScope(
        slot_ids=tuple(str(item) for item in _sequence(raw_scope.get("slot_ids", ()), "Scope slots")),
        block_ids=tuple(str(item) for item in _sequence(raw_scope.get("block_ids", ()), "Scope blocks")),
        resource_ids=tuple(str(item) for item in _sequence(raw_scope.get("resource_ids", ()), "Scope resources")),
        diagnostic_ids=tuple(str(item) for item in _sequence(raw_scope.get("diagnostic_ids", ()), "Scope diagnostics")),
        inputs=tuple(
            GenerationInput(
                id=_text(item, "id"),
                kind=_text(item, "kind"),
                value=_typed_value(item.get("value")),
                fingerprint=_fingerprint(item, "fingerprint"),
                source_ids=tuple(str(source) for source in _sequence(item.get("source_ids", ()), "Generation Input sources")),
            )
            for item in (
                _object(value, "Generation Input")
                for value in _list(raw_scope.get("inputs", []), "Generation Inputs")
            )
        ),
        fingerprint=_fingerprint(raw_scope, "fingerprint"),
    )
    evidence = tuple(
        EvidenceBinding(
            output=_text(item, "output"),
            object_id=_text(item, "object_id"),
            object_fingerprint=_fingerprint(item, "object_fingerprint"),
            rationale=_text(item, "rationale"),
            field_id=_optional_text(item.get("field_id")),
            source_locator=_optional_text(item.get("source_locator")),
        )
        for item in (
            _object(value, "Evidence Binding")
            for value in _list(document.get("evidence", []), "Evidence Bindings")
        )
    )
    review_status = _text(document, "review_status")
    generator_kind = _text(document, "generator_kind")
    if review_status not in {"not-required", "accepted"}:
        raise ValueError("Content Artifact Generation review status is invalid")
    if generator_kind not in {"deterministic", "model"}:
        raise ValueError("Content Artifact Generator kind is invalid")
    return GenerationResult(
        block_id=_text(document, "block_id"),
        generator_id=_text(document, "generator_id"),
        generator_handler=str(document.get("generator_handler", "")),
        generator_version=_text(document, "generator_version"),
        instruction_fingerprint=_fingerprint(document, "instruction_fingerprint"),
        parameter_fingerprint=_fingerprint(document, "parameter_fingerprint"),
        scope=scope,
        value=str(document.get("value", "")),
        output_fingerprint=_fingerprint(document, "output_fingerprint"),
        evidence=evidence,
        review_status=review_status,  # type: ignore[arg-type]
        fingerprint=_fingerprint(document, "fingerprint"),
        generator_kind=generator_kind,  # type: ignore[arg-type]
        provider_id=_optional_text(document.get("provider_id")),
        model=_optional_text(document.get("model")),
        request_fingerprint=str(document.get("request_fingerprint", "")),
        usage=(dict(document["usage"]) if isinstance(document.get("usage"), dict) else None),
        cost=(dict(document["cost"]) if isinstance(document.get("cost"), dict) else None),
    )


def _portable_path(path: Path, root: Path) -> str:
    resolved = path.resolve()
    try:
        return resolved.relative_to(root).as_posix()
    except ValueError:
        return str(resolved)


def _typed_value_document(value: Any) -> Any:
    if isinstance(value, Decimal):
        return {"$atomdocs_type": "decimal", "value": str(value)}
    if isinstance(value, dict):
        return {
            str(key): _typed_value_document(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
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
        return {str(key): _typed_value(item) for key, item in value.items()}
    return value


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"Content Artifact {label} must be an object")
    return dict(value)


def _list(value: Any, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"Content Artifact {label} must be a list")
    return value


def _sequence(value: Any, label: str) -> list[Any] | tuple[Any, ...]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"Content Artifact {label} must be a sequence")
    return value


def _text(document: dict[str, Any], key: str) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Content Artifact {key} must be non-empty text")
    return value


def _optional_text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _fingerprint(document: dict[str, Any], key: str) -> str:
    value = _text(document, key)
    digest = value.removeprefix("sha256:")
    if len(digest) != 64 or any(
        character not in "0123456789abcdef" for character in digest
    ):
        raise ValueError(f"Content Artifact {key} must use sha256")
    return value
