"""Stable JSON codec for persisted Template Definition Graph artifacts."""

from __future__ import annotations

from typing import Any

from atomdocs.content_generation import (
    _generation_declaration,
    _generation_document,
)
from atomdocs.content_models import (
    BlockDefinition,
    BlockGraph,
    Slot,
    Template,
    parse_transclusion_target,
)

TEMPLATE_ARTIFACT_SCHEMA_VERSION = "1"


def template_artifact_document(template: Template) -> dict[str, Any]:
    return {
        "schema_version": TEMPLATE_ARTIFACT_SCHEMA_VERSION,
        "id": template.id,
        "version": template.version,
        "slots": [
            {
                "id": slot.id,
                "provider_kind": slot.provider_kind,
                "required": slot.required,
                "value_kind": slot.value_kind,
                "class_id": slot.class_id,
            }
            for slot in template.slots
        ],
        "graph": {
            "root_id": template.graph.root_id,
            "nodes": [
                {
                    "id": node.id,
                    "kind": node.kind,
                    "realization_mode": node.realization_mode,
                    "parent_id": node.parent_id,
                    "order": node.order,
                    "slot_ids": node.slot_ids,
                    "role": node.role,
                    "text": node.text,
                    "language": node.language,
                    "items": node.items,
                    "rows": node.rows,
                    "alt_text": node.alt_text,
                    "resource_ref": node.resource_ref,
                    "generation": (
                        _generation_document(node.generation)
                        if node.generation is not None
                        else None
                    ),
                    "transclusion": (
                        node.transclusion.canonical
                        if node.transclusion is not None
                        else None
                    ),
                    "literal": node.literal,
                    "mode_source": node.mode_source,
                }
                for node in template.graph.nodes
            ],
        },
    }


def template_from_artifact(document: dict[str, Any]) -> Template:
    if document.get("schema_version") != TEMPLATE_ARTIFACT_SCHEMA_VERSION:
        raise ValueError("unsupported Template Artifact schema")
    raw_slots = document.get("slots")
    raw_graph = document.get("graph")
    if not isinstance(raw_slots, list) or not isinstance(raw_graph, dict):
        raise ValueError("Template Artifact structure is invalid")
    raw_nodes = raw_graph.get("nodes")
    if not isinstance(raw_nodes, list):
        raise ValueError("Template Artifact nodes are invalid")
    slots = tuple(_slot(item) for item in raw_slots)
    nodes = tuple(_definition(item) for item in raw_nodes)
    return Template(
        id=_text(document, "id"),
        version=_fingerprint(document, "version"),
        slots=slots,
        graph=BlockGraph(_text(raw_graph, "root_id"), nodes),
    )


def _slot(raw: Any) -> Slot:
    if not isinstance(raw, dict):
        raise ValueError("Template Artifact Slot is invalid")
    provider_kind = str(raw.get("provider_kind") or "object")
    value_kind = str(raw.get("value_kind") or "object")
    if provider_kind not in {"object", "diagnostic-instances"}:
        raise ValueError("Template Artifact Slot provider kind is invalid")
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
        raise ValueError("Template Artifact Slot value kind is invalid")
    class_id = raw.get("class_id")
    return Slot(
        id=_text(raw, "id"),
        provider_kind=provider_kind,  # type: ignore[arg-type]
        required=bool(raw.get("required", True)),
        value_kind=value_kind,  # type: ignore[arg-type]
        class_id=str(class_id) if class_id is not None else None,
    )


def _definition(raw: Any) -> BlockDefinition:
    if not isinstance(raw, dict):
        raise ValueError("Template Artifact Block Definition is invalid")
    generation = raw.get("generation")
    transclusion = raw.get("transclusion")
    kind = _text(raw, "kind")
    realization_mode = _text(raw, "realization_mode")
    mode_source = _text(raw, "mode_source")
    if kind not in {
        "document",
        "heading",
        "paragraph",
        "code",
        "unordered_list",
        "ordered_list",
        "table",
        "media",
        "transclusion",
    }:
        raise ValueError("Template Artifact Block kind is invalid")
    if realization_mode not in {
        "fixed",
        "parametric",
        "generated",
        "transcluded",
    }:
        raise ValueError("Template Artifact realization mode is invalid")
    if mode_source not in {"inferred", "explicit"}:
        raise ValueError("Template Artifact mode source is invalid")
    raw_rows = raw.get("rows", ())
    if not isinstance(raw_rows, (list, tuple)):
        raise ValueError("Template Artifact rows are invalid")
    return BlockDefinition(
        id=_text(raw, "id"),
        kind=kind,  # type: ignore[arg-type]
        realization_mode=realization_mode,  # type: ignore[arg-type]
        parent_id=(str(raw["parent_id"]) if raw.get("parent_id") is not None else None),
        order=int(raw.get("order", 0)),
        slot_ids=tuple(str(item) for item in raw.get("slot_ids", ())),
        role=str(raw["role"]) if raw.get("role") is not None else None,
        text=str(raw.get("text", "")),
        language=str(raw.get("language", "")),
        items=tuple(str(item) for item in raw.get("items", ())),
        rows=tuple(tuple(str(cell) for cell in row) for row in raw_rows),
        alt_text=str(raw.get("alt_text", "")),
        resource_ref=str(raw.get("resource_ref", "")),
        generation=(
            _generation_declaration({"generation": dict(generation)}, _text(raw, "id"))
            if isinstance(generation, dict)
            else None
        ),
        transclusion=(
            parse_transclusion_target(str(transclusion))
            if transclusion is not None
            else None
        ),
        literal=bool(raw.get("literal", False)),
        mode_source=mode_source,  # type: ignore[arg-type]
    )


def _text(document: dict[str, Any], key: str) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Template Artifact {key} must be non-empty text")
    return value


def _fingerprint(document: dict[str, Any], key: str) -> str:
    value = _text(document, key)
    digest = value.removeprefix("sha256:")
    if len(digest) != 64 or any(
        character not in "0123456789abcdef" for character in digest
    ):
        raise ValueError(f"Template Artifact {key} must use sha256")
    return value
