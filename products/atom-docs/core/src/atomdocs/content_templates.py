"""Load Markdown and editable Block Tree sources into Template graphs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from atomdocs.content_generation import _generation_declaration
from atomdocs.content_input import (
    input_slots,
    load_input,
    parse_input,
    resolve_input_path,
)
from atomdocs.content_models import (
    BlockDefinition,
    BlockGraph,
    RealizationMode,
    Slot,
    Template,
    _InputBlock,
    parse_transclusion_target,
)
from atomdocs.content_reference_binding import _reference_slot_ids
from atomdocs.contracts import ContentSpec
from atomdocs.errors import ContentError
from atomdocs.fingerprints import fingerprint_text
from atomdocs.generation_registry import (
    generation_registry_path,
    load_generation_registry,
)
from atomdocs.incremental import (
    BuildArtifact,
    BuildNode,
    IncrementalExecutor,
    project_artifact_store,
)
from atomdocs.template_artifact import (
    template_artifact_document,
    template_from_artifact,
)


def load_template(
    spec: ContentSpec,
    project_root: Path,
    template_dirs: tuple[Path, ...],
    *,
    source: str | None = None,
    segment_registry: dict[str, Any] | None = None,
) -> Template:
    reference = source or spec.drafts[spec.resolved_entry_draft()].source
    source_path = resolve_input_path(reference, project_root, template_dirs)
    source_text = load_input(reference, project_root, template_dirs)
    selected_registry = segment_registry
    if selected_registry is None and not reference.casefold().endswith(
        (".blocks.yaml", ".blocks.yml")
    ):
        registry_path = generation_registry_path(source_path)
        if registry_path.is_file():
            selected_registry = load_generation_registry(registry_path)
    source_input = BuildArtifact.input(
        key=f"template-source:{reference}",
        kind="template-source",
        payload={
            "reference": reference,
            "source_fingerprint": fingerprint_text(source_text),
            "generation_registry": selected_registry,
        },
    )
    node_key = f"template-definition-graph:{reference}"
    execution = IncrementalExecutor(
        project_artifact_store(project_root, "templates")
    ).execute(
        (
            BuildNode(
                key=node_key,
                kind="template-definition-graph",
                producer="atomdocs.content-template-parser",
                producer_version="1",
                dependencies=(source_input.key,),
                configuration={
                    "declared_slots": sorted(spec.slots),
                    "source_kind": (
                        "block-tree"
                        if reference.casefold().endswith((".blocks.yaml", ".blocks.yml"))
                        else "markdown"
                    ),
                },
                action=lambda _dependencies: template_artifact_document(
                    _load_template_uncached(
                        spec,
                        project_root,
                        template_dirs,
                        source=reference,
                        segment_registry=selected_registry,
                    )
                ),
            ),
        ),
        inputs=(source_input,),
        targets=(node_key,),
    )
    payload = execution.artifact(node_key).payload
    if not isinstance(payload, dict):
        raise ContentError("[QG-CONTENT-TEMPLATE] cached Template Artifact is invalid")
    try:
        return template_from_artifact(payload)
    except ValueError as exc:
        raise ContentError(
            f"[QG-CONTENT-TEMPLATE] cached Template Artifact is invalid: {exc}"
        ) from exc


def _load_template_uncached(
    spec: ContentSpec,
    project_root: Path,
    template_dirs: tuple[Path, ...],
    *,
    source: str | None = None,
    segment_registry: dict[str, Any] | None = None,
) -> Template:
    reference = source or spec.drafts[spec.resolved_entry_draft()].source
    source_text = load_input(reference, project_root, template_dirs)
    if reference.casefold().endswith((".blocks.yaml", ".blocks.yml")):
        return _load_tree_template(
            reference,
            source_text,
            declared_slots=set(spec.slots),
        )
    if any(delimiter in source_text for delimiter in ("{{", "}}", "{%", "%}", "{#", "#}")):
        raise ContentError(
            "[QG-CONTENT-TEMPLATE] unsupported interpolation syntax; "
            "use Wiki Links or Reverse Wiki Links"
        )
    if segment_registry is None:
        source_path = resolve_input_path(reference, project_root, template_dirs)
        registry_path = generation_registry_path(source_path)
        if registry_path.is_file():
            segment_registry = load_generation_registry(registry_path)
    inputs = parse_input(source_text)
    definitions: list[BlockDefinition] = [
        BlockDefinition("document", "document", "fixed", None, 0)
    ]
    heading_stack: list[tuple[int, str]] = []
    segment_position: dict[str, int] = {}
    all_slots: set[str] = set()
    for order, item in enumerate(inputs, 1):
        slots = input_slots(item, declared_slots=set(spec.slots))
        all_slots.update(slots)
        if item.kind == "heading":
            while heading_stack and heading_stack[-1][0] >= item.source_level:
                heading_stack.pop()
            parent_id = heading_stack[-1][1] if heading_stack else "document"
            heading_stack.append((item.source_level, item.id))
        else:
            parent_id = heading_stack[-1][1] if heading_stack else "document"
        block_id = item.id
        if item.segment_id is not None:
            position = segment_position.get(item.segment_id, 0)
            segment_position[item.segment_id] = position + 1
            if (
                position == 0
                and item.segment_id != "document"
                and item.segment_id
                not in {definition.id for definition in definitions}
            ):
                block_id = item.segment_id
        generation = (
            _registry_generation_declaration(
                segment_registry,
                item.segment_id,
                block_id,
            )
            if item.segment_id is not None
            else None
        )
        definitions.append(
            BlockDefinition(
                id=block_id,
                kind=item.kind,
                realization_mode=(
                    "transcluded"
                    if item.transclusion is not None
                    else "generated"
                    if generation is not None
                    else "parametric"
                    if slots
                    else "fixed"
                ),
                parent_id=parent_id,
                order=order,
                slot_ids=tuple(sorted(slots)),
                role=item.role,
                text=item.text,
                language=item.language,
                items=item.items,
                rows=item.rows,
                alt_text=item.alt_text,
                resource_ref=item.resource_ref,
                transclusion=item.transclusion,
                generation=generation,
                literal=item.kind == "code",
            )
        )
    try:
        graph = BlockGraph("document", tuple(definitions))
    except ValueError as exc:
        raise ContentError(f"[QG-CONTENT-GRAPH] {exc}") from exc
    return Template(
        id=reference,
        version=fingerprint_text(source_text),
        slots=tuple(Slot(slot_id) for slot_id in sorted(all_slots)),
        graph=graph,
    )



def _load_tree_template(
    reference: str,
    source: str,
    *,
    declared_slots: set[str],
) -> Template:
    """Compile an editable Template Block Tree source into a definition graph."""

    try:
        payload = yaml.safe_load(source)
    except yaml.YAMLError as exc:
        raise ContentError(
            f"[QG-CONTENT-TEMPLATE] invalid Block Tree YAML: {exc}"
        ) from exc
    if not isinstance(payload, dict) or str(payload.get("schema_version")) != "1":
        raise ContentError(
            "[QG-CONTENT-TEMPLATE] Block Tree source requires schema_version: '1'"
        )
    raw_blocks = payload.get("blocks")
    if not isinstance(raw_blocks, list) or not raw_blocks:
        raise ContentError(
            "[QG-CONTENT-GRAPH] Block Tree source must define at least one Block"
        )
    definitions: list[BlockDefinition] = [
        BlockDefinition("document", "document", "fixed", None, 0, literal=True)
    ]
    all_slots: set[str] = set()
    allowed_kinds = {
        "heading",
        "paragraph",
        "code",
        "unordered_list",
        "ordered_list",
        "table",
        "media",
        "transclusion",
    }
    allowed_fields = {
        "id",
        "parent_id",
        "kind",
        "role",
        "mode",
        "content",
        "language",
        "alt_text",
        "resource_ref",
        "generation",
        "target",
    }
    for order, raw in enumerate(raw_blocks, 1):
        if not isinstance(raw, dict):
            raise ContentError(
                f"[QG-CONTENT-GRAPH] Block Tree item {order} must be an object"
            )
        unknown_fields = sorted(set(raw) - allowed_fields)
        if unknown_fields:
            raise ContentError(
                f"[QG-CONTENT-GRAPH] Block Tree item {order} has unsupported "
                f"fields: {', '.join(unknown_fields)}"
            )
        block_id = str(raw.get("id", "")).strip()
        kind = str(raw.get("kind", "paragraph")).strip()
        parent_id = str(raw.get("parent_id", "document")).strip()
        mode = str(raw.get("mode", "auto")).strip()
        if not block_id or block_id == "document":
            raise ContentError(
                f"[QG-CONTENT-GRAPH] invalid Block id at item {order}"
            )
        if kind not in allowed_kinds:
            raise ContentError(
                f"[QG-CONTENT-GRAPH] unsupported Block kind {kind!r}"
            )
        if mode not in {"auto", "fixed", "parametric", "generated", "transcluded"}:
            raise ContentError(
                f"[QG-CONTENT-GRAPH] unsupported realization mode {mode!r}"
            )
        if kind == "transclusion" and mode not in {"auto", "transcluded"}:
            raise ContentError(
                f"[QG-CONTENT-TRANSCLUSION] Block {block_id!r} must use "
                "auto or transcluded mode"
            )
        if kind != "transclusion" and mode == "transcluded":
            raise ContentError(
                f"[QG-CONTENT-TRANSCLUSION] mode transcluded requires "
                f"Block kind transclusion at {block_id!r}"
            )
        if kind == "code" and mode not in {"auto", "fixed"}:
            raise ContentError(
                f"[QG-CONTENT-GRAPH] Code Block {block_id!r} must be fixed"
            )
        if mode == "generated" and kind not in {"heading", "paragraph"}:
            raise ContentError(
                f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} "
                "must be a heading or paragraph leaf"
            )
        content = str(raw.get("content", ""))
        transclusion = (
            parse_transclusion_target(str(raw.get("target", "")))
            if kind == "transclusion"
            else None
        )
        if kind != "transclusion" and raw.get("target") is not None:
            raise ContentError(
                f"[QG-CONTENT-TRANSCLUSION] target is only valid for "
                f"Block kind transclusion at {block_id!r}"
            )
        text = content if kind in {"heading", "paragraph", "code"} else ""
        language = str(raw.get("language", "")).strip() if kind == "code" else ""
        items = (
            tuple(line for line in content.splitlines() if line.strip())
            if kind in {"unordered_list", "ordered_list"}
            else ()
        )
        rows = (
            tuple(
                tuple(cell.strip() for cell in line.split("|"))
                for line in content.splitlines()
                if line.strip()
            )
            if kind == "table"
            else ()
        )
        if kind == "table" and rows:
            width = len(rows[0])
            if not width or any(len(row) != width for row in rows):
                raise ContentError(
                    f"[QG-CONTENT-GRAPH] table Block {block_id!r} has "
                    "inconsistent row widths"
                )
        alt_text = str(raw.get("alt_text", content if kind == "media" else ""))
        resource_ref = str(raw.get("resource_ref", ""))
        input_block = _InputBlock(
            id=block_id,
            kind=kind,  # type: ignore[arg-type]
            role=(str(raw["role"]).strip() if raw.get("role") else None),
            text=text,
            language=language,
            items=items,
            rows=rows,
            alt_text=alt_text,
            resource_ref=resource_ref,
            transclusion=transclusion,
        )
        inferred_slots = input_slots(input_block, declared_slots=declared_slots)
        selected_mode: RealizationMode = (
            "transcluded"
            if transclusion is not None
            else
            "generated"
            if mode == "generated"
            else
            "fixed"
            if mode == "fixed"
            else "parametric"
            if mode == "parametric" or inferred_slots
            else "fixed"
        )
        slots = (
            set()
            if mode == "fixed" or kind in {"code", "transclusion"}
            else inferred_slots
        )
        if kind not in {"code", "transclusion"}:
            slots.update(
                _reference_slot_ids(
                    text,
                    *items,
                    *(cell for row in rows for cell in row),
                    alt_text,
                )
            )
        generation = _generation_declaration(raw, block_id) if mode == "generated" else None
        if raw.get("references") is not None:
            raise ContentError(
                f"[QG-CONTENT-REFERENCE] Block {block_id!r} must declare "
                "Wiki Links and Reverse Wiki Links inline"
            )
        if generation is not None:
            slots.update(generation.scope_slots)
        all_slots.update(slots)
        definitions.append(
            BlockDefinition(
                id=block_id,
                kind=kind,  # type: ignore[arg-type]
                realization_mode=selected_mode,
                parent_id=parent_id,
                order=order,
                slot_ids=tuple(sorted(slots)),
                role=input_block.role,
                text=text,
                language=language,
                items=items,
                rows=rows,
                alt_text=alt_text,
                resource_ref=resource_ref,
                generation=generation,
                transclusion=transclusion,
                literal=mode == "fixed" or (mode == "auto" and not inferred_slots),
                mode_source="inferred" if mode == "auto" else "explicit",
            )
        )
    try:
        graph = BlockGraph("document", tuple(definitions))
    except ValueError as exc:
        raise ContentError(f"[QG-CONTENT-GRAPH] {exc}") from exc
    generated_ids = {
        definition.id
        for definition in graph.nodes
        if definition.generation is not None
    }
    generated_parents = {
        definition.parent_id
        for definition in graph.nodes
        if definition.parent_id in generated_ids
    }
    if generated_parents:
        raise ContentError(
            "[QG-CONTENT-GENERATION] Generated Blocks must be leaves: "
            f"{sorted(generated_parents)}"
        )
    return Template(
        id=reference,
        version=fingerprint_text(source),
        slots=tuple(Slot(slot_id) for slot_id in sorted(all_slots)),
        graph=graph,
    )


def _registry_generation_declaration(
    segment_registry: dict[str, Any] | None,
    segment_id: str,
    block_id: str,
) -> Any:
    """Build a Generation Declaration from the sidecar registry entry."""
    if not isinstance(segment_registry, dict):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Segment {segment_id!r} "
            f"for Block {block_id!r} has no status registry"
        )
    segments = segment_registry.get("segments")
    entry = segments.get(segment_id) if isinstance(segments, dict) else None
    if not isinstance(entry, dict):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Segment {segment_id!r} "
            f"for Block {block_id!r} is not registered"
        )
    declaration_source = {
        key: entry[key]
        for key in (
            "generator",
            "instruction",
            "scope",
            "output_kind",
            "traceability",
            "review",
            "accepted_output_fingerprint",
            "accepted_result",
        )
        if entry.get(key) is not None
    }
    declaration_source["segment_id"] = segment_id
    return _generation_declaration({"generation": declaration_source}, block_id)
