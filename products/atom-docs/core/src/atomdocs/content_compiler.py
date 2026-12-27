"""Bind Content Slots, execute Generation, and realize immutable Blocks."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import re
from typing import Any

from atomdocs.content_materials import project_material_transclusion
from atomdocs.content_models import (
    Block,
    BlockDefinition,
    BlockGraph,
    Content,
    ContentBlockKind,
    ContextProvider,
    MaterialTarget,
    Resource,
    SlotBinding,
    Template,
    TransclusionValue,
    origin_value,
)
from atomdocs.content_references import (
    InlineText,
    Reference,
    ReferenceResolution,
    parse_inline_references,
)
from atomdocs.content_reference_binding import _context_reference_resolver
from atomdocs.content_resources import _resolve_resource
from atomdocs.content_templates import load_template
from atomdocs.contracts import ContentSpec, GeneratorSpec, SlotValueKind
from atomdocs.data_models import Object
from atomdocs.errors import ContentError
from atomdocs.fingerprints import fingerprint_value
from atomdocs.generation import (
    ContentGenerator,
    GenerationDeclaration,
    GenerationInput,
    GenerationRequest,
    GenerationResult,
    GenerationScope,
    create_generation_request,
    execute_generation,
    replay_accepted_generation,
)


def compile_content(
    spec: ContentSpec,
    objects: dict[str, Object],
    project_root: Path,
    template_dirs: tuple[Path, ...],
    context_providers: dict[str, ContextProvider] | None = None,
    generator_specs: dict[str, GeneratorSpec] | None = None,
    generators: dict[str, ContentGenerator] | None = None,
    *,
    source: str | None = None,
    template: Template | None = None,
    transclusions: dict[str, TransclusionValue] | None = None,
    reference_targets: dict[str, ReferenceResolution] | None = None,
    execute_generators: bool = True,
    generation_requests: list[GenerationRequest] | None = None,
    target_generation_block_id: str | None = None,
) -> tuple[Template, Content]:
    """Compile one Draft source, bind optional Data Slots, and realize Blocks."""

    template = template or load_template(
        spec,
        project_root,
        template_dirs,
        source=source,
    )
    required_slots = {slot.id for slot in template.slots}
    unknown_overrides = set(spec.slots) - required_slots
    if unknown_overrides:
        raise ContentError(
            "[QG-CONTENT-SLOTS] slot bindings target variables absent from Template: "
            f"{sorted(unknown_overrides)}"
        )
    providers = context_providers or {}
    selected_values: dict[str, Any] = {}
    selected_bindings: list[SlotBinding] = []
    missing: dict[str, str] = {}
    for slot in sorted(required_slots):
        binding_spec = spec.slots.get(slot)
        if binding_spec is not None:
            if binding_spec.value_kind == "diagnostic_set":
                provider = _context_provider(providers, binding_spec.provider)
                if provider is None:
                    missing[slot] = binding_spec.provider
                    continue
                value = provider.value
                provider_kind = provider.kind
                provider_id = provider.id
                provider_fingerprint = provider.fingerprint
            else:
                object_ = objects.get(binding_spec.provider)
                if object_ is None:
                    missing[slot] = binding_spec.provider
                    continue
                if (
                    binding_spec.class_id is not None
                    and object_.class_.id != binding_spec.class_id
                ):
                    raise ContentError(
                        f"[QG-CONTENT-SLOTS] Slot {slot!r} requires Class "
                        f"{binding_spec.class_id!r}, got {object_.class_.id!r}"
                    )
                property_ = (
                    object_.property(binding_spec.property_id or "")
                    if binding_spec.property_id is not None
                    else None
                )
                value = (
                    object_.as_context()
                    if binding_spec.value_kind == "object"
                    else property_.value
                    if property_ is not None
                    else None
                )
                provider_kind = "object"
                provider_id = object_.id
                provider_fingerprint = (
                    property_.fingerprint
                    if property_ is not None
                    else object_.fingerprint
                )
            _validate_slot_value(slot, binding_spec.value_kind, value)
            selected_values[slot] = value
            selected_bindings.append(
                SlotBinding(
                    slot_id=slot,
                    provider_kind=provider_kind,
                    provider_id=provider_id,
                    provider_fingerprint=provider_fingerprint,
                    value_kind=binding_spec.value_kind,
                    property_id=property_.id if property_ is not None else None,
                )
            )
        elif slot in providers:
            provider = providers[slot]
            _validate_slot_value(slot, provider.value_kind, provider.value)
            selected_values[slot] = provider.value
            selected_bindings.append(
                SlotBinding(
                    slot,
                    provider.kind,
                    provider.id,
                    provider.fingerprint,
                    provider.value_kind,
                )
            )
        elif slot in objects:
            object_ = objects[slot]
            selected_values[slot] = object_.as_context()
            selected_bindings.append(
                SlotBinding(
                    slot,
                    "object",
                    slot,
                    object_.fingerprint,
                )
            )
        else:
            missing[slot] = slot
    if missing:
        raise ContentError(
            f"[QG-CONTENT-SLOTS] required Slots have no Object binding: {missing}"
        )
    bindings = tuple(selected_bindings)
    resolved_binding = {binding.slot_id: binding for binding in bindings}
    template = replace(
        template,
        slots=tuple(
            replace(
                slot,
                provider_kind=resolved_binding[slot.id].provider_kind,
                value_kind=resolved_binding[slot.id].value_kind,
                class_id=(
                    objects[resolved_binding[slot.id].provider_id].class_.id
                    if resolved_binding[slot.id].provider_kind == "object"
                    and resolved_binding[slot.id].value_kind == "object"
                    else None
                ),
            )
            for slot in template.slots
        ),
    )
    context = selected_values
    try:
        realized_blocks: list[Block] = []
        realized_resources: list[Resource] = []
        generation_results: list[GenerationResult] = []
        found_generation_target = target_generation_block_id is None
        for definition in template.graph.nodes:
            generated_value: str | None = None
            if definition.generation is not None:
                declaration = definition.generation
                configured = (generator_specs or {}).get(declaration.generator_id)
                needs_configuration = (
                    execute_generators
                    or generation_requests is not None
                    or declaration.accepted_result is not None
                )
                if configured is None and needs_configuration:
                    raise ContentError(
                        "[QG-CONTENT-GENERATION] Generated Block "
                        f"{definition.id!r} selects unknown Generator "
                        f"{declaration.generator_id!r}"
                    )
                if configured is not None:
                    scope = _generation_scope(
                        definition,
                        declaration,
                        selected_values,
                        resolved_binding,
                        objects,
                        tuple(realized_blocks),
                        tuple(realized_resources),
                    )
                    request = create_generation_request(
                        block_id=definition.id,
                        declaration=declaration,
                        generator_version=configured.version,
                        generator_parameters=configured.parameters,
                        scope=scope,
                        generator_kind=configured.kind,
                        provider_id=configured.provider,
                        model=configured.model,
                    )
                    is_target = definition.id == target_generation_block_id
                    if is_target:
                        found_generation_target = True
                        if configured.kind != "model":
                            raise ContentError(
                                "[QG-CONTENT-GENERATION] explicit Candidate "
                                f"generation requires a model Generator: {definition.id!r}"
                            )
                        if generation_requests is not None:
                            generation_requests.append(request)
                    elif configured.kind == "model":
                        if declaration.review != "required":
                            raise ContentError(
                                "[QG-CONTENT-GENERATION] Model Generated Block "
                                f"{definition.id!r} must require review"
                            )
                        if execute_generators or declaration.accepted_result is not None:
                            result = replay_accepted_generation(
                                declaration=declaration,
                                request=request,
                            )
                            generation_results.append(result)
                            generated_value = result.value
                    elif execute_generators:
                        handler = configured.handler or ""
                        generator = (generators or {}).get(handler)
                        if generator is None:
                            raise ContentError(
                                "[QG-CONTENT-GENERATION] Generator "
                                f"{declaration.generator_id!r} selects unknown handler "
                                f"{handler!r}"
                            )
                        result = execute_generation(
                            block_id=definition.id,
                            declaration=declaration,
                            generator_handler=handler,
                            generator_version=configured.version,
                            generator_parameters=configured.parameters,
                            generator=generator,
                            scope=scope,
                        )
                        generation_results.append(result)
                        generated_value = result.value
            block, resource = _realize_block(
                definition,
                context,
                template.graph,
                project_root,
                generated_value=generated_value,
                transclusions=transclusions or {},
                bindings=resolved_binding,
                objects=objects,
                reference_targets=reference_targets or {},
            )
            realized_blocks.append(block)
            if resource is not None:
                realized_resources.append(resource)
        if not found_generation_target:
            raise ContentError(
                "[QG-CONTENT-GENERATION] Generated Block not found: "
                f"{target_generation_block_id!r}"
            )
        blocks = tuple(realized_blocks)
        resources = tuple(realized_resources)
        if len({resource.id for resource in resources}) != len(resources):
            raise ContentError("[QG-CONTENT-RESOURCE] Resource ids must be unique")
        graph = BlockGraph(template.graph.root_id, blocks)
    except Exception as exc:
        if isinstance(exc, ContentError):
            raise
        raise ContentError(
            f"[QG-CONTENT-REALIZATION] Template {template.id!r} failed: {exc}"
        ) from exc
    content_value = {
        "template": [template.id, template.version],
        "bindings": [
            [
                item.slot_id,
                item.provider_kind,
                item.provider_id,
                item.provider_fingerprint,
                item.value_kind,
                item.field_id,
            ]
            for item in bindings
        ],
        "blocks": [
            {
                "id": block.id,
                "definition": block.definition_id,
                "kind": block.kind,
                "parent": block.parent_id,
                "order": block.order,
                "bindings": block.binding_ids,
                "role": block.role,
                "text": block.text,
                "language": block.language,
                "depth": block.depth,
                "items": block.items,
                "rows": block.rows,
                "alt_text": block.alt_text,
                "resource_id": block.resource_id,
                "references": [
                    [
                        reference.kind,
                        reference.path,
                        reference.start,
                        reference.end,
                        reference.text,
                        reference.target,
                        reference.target_kind,
                        reference.target_id,
                        reference.target_fingerprint,
                        reference.lineage,
                    ]
                    for reference in block.references
                ],
                "origin": origin_value(block.origin),
            }
            for block in graph.nodes
        ],
        "resources": [
            [
                resource.id,
                resource.media_type,
                resource.fingerprint,
                resource.source,
            ]
            for resource in resources
        ],
        "generation_results": [
            {
                "block": item.block_id,
                "generator": item.generator_id,
                "scope": item.scope.fingerprint,
                "output": item.output_fingerprint,
                "evidence": [
                    [binding.output, binding.object_id, binding.object_fingerprint]
                    for binding in item.evidence
                ],
                "review": item.review_status,
                "fingerprint": item.fingerprint,
            }
            for item in generation_results
        ],
    }
    return template, Content(
        template.id,
        template.version,
        bindings,
        resources,
        tuple(generation_results),
        graph,
        fingerprint_value(content_value),
    )


def _context_provider(
    providers: dict[str, ContextProvider],
    provider_id: str,
) -> ContextProvider | None:
    direct = providers.get(provider_id)
    if direct is not None:
        return direct
    return next(
        (provider for provider in providers.values() if provider.id == provider_id),
        None,
    )


def _generation_scope(
    definition: BlockDefinition,
    declaration: GenerationDeclaration,
    values: dict[str, Any],
    bindings: dict[str, SlotBinding],
    objects: dict[str, Object],
    realized_blocks: tuple[Block, ...],
    realized_resources: tuple[Resource, ...],
) -> GenerationScope:
    inputs: list[GenerationInput] = []
    unknown_slots = set(declaration.scope_slots) - set(values)
    if unknown_slots:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {definition.id!r} "
            f"selects unknown Scope Slots: {sorted(unknown_slots)}"
        )
    for slot_id in declaration.scope_slots:
        binding = bindings[slot_id]
        source_ids: tuple[str, ...] = ()
        if binding.provider_kind == "object":
            object_ = objects.get(binding.provider_id)
            if object_ is not None:
                source_ids = tuple(
                    source_id for source_id, _ in object_.source_fingerprints
                )
        inputs.append(
            GenerationInput(
                id=f"slot:{slot_id}",
                kind=binding.value_kind,
                value=values[slot_id],
                fingerprint=binding.provider_fingerprint,
                source_ids=source_ids,
            )
        )
    blocks = {block.id: block for block in realized_blocks}
    unknown_blocks = set(declaration.scope_blocks) - set(blocks)
    if unknown_blocks:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {definition.id!r} "
            "can only reference already realized Scope Blocks: "
            f"{sorted(unknown_blocks)}"
        )
    for block_id in declaration.scope_blocks:
        block = blocks[block_id]
        inputs.append(
            GenerationInput(
                id=f"block:{block_id}",
                kind="block",
                value=block,
                fingerprint=fingerprint_value(
                    {
                        "id": block.id,
                        "definition": block.definition_id,
                        "text": block.text,
                        "items": block.items,
                        "rows": block.rows,
                    }
                ),
            )
        )
    resources = {resource.id: resource for resource in realized_resources}
    unknown_resources = set(declaration.scope_resources) - set(resources)
    if unknown_resources:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {definition.id!r} "
            "can only reference already resolved Resources: "
            f"{sorted(unknown_resources)}"
        )
    for resource_id in declaration.scope_resources:
        resource = resources[resource_id]
        inputs.append(
            GenerationInput(
                id=f"resource:{resource_id}",
                kind="resource",
                value=resource,
                fingerprint=resource.fingerprint,
            )
        )
    diagnostic_ids = tuple(declaration.scope_diagnostics)
    diagnostic_sources = [
        value
        for value in values.values()
        if isinstance(value, dict) and isinstance(value.get("instances"), (list, tuple))
    ]
    diagnostics = {
        str(item.get("id")): item
        for source in diagnostic_sources
        for item in source["instances"]
        if isinstance(item, dict) and item.get("id")
    }
    unknown_diagnostics = set(diagnostic_ids) - set(diagnostics)
    if unknown_diagnostics:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {definition.id!r} "
            f"selects unknown Diagnostics: {sorted(unknown_diagnostics)}"
        )
    for diagnostic_id in diagnostic_ids:
        diagnostic = diagnostics[diagnostic_id]
        inputs.append(
            GenerationInput(
                id=f"diagnostic:{diagnostic_id}",
                kind="diagnostic",
                value=diagnostic,
                fingerprint=(
                    str(diagnostic["fingerprint"])
                    if diagnostic.get("fingerprint")
                    else fingerprint_value(diagnostic)
                ),
            )
        )
    return GenerationScope.create(
        slot_ids=declaration.scope_slots,
        block_ids=declaration.scope_blocks,
        resource_ids=declaration.scope_resources,
        diagnostic_ids=diagnostic_ids,
        inputs=tuple(inputs),
    )


def _validate_slot_value(
    slot_id: str,
    value_kind: SlotValueKind,
    value: Any,
) -> None:
    valid = True
    if value_kind == "object":
        valid = isinstance(value, dict)
    elif value_kind == "diagnostic_set":
        valid = isinstance(value, dict)
    elif value_kind == "scalar":
        valid = value is None or isinstance(value, (str, int, float, bool))
    elif value_kind == "rich_text":
        valid = isinstance(value, str)
    elif value_kind == "entity_reference":
        valid = isinstance(value, str) and bool(value)
    elif value_kind == "table_model":
        valid = (
            isinstance(value, (list, tuple))
            and all(isinstance(row, (list, tuple, dict)) for row in value)
        )
    elif value_kind == "chart_specification":
        valid = isinstance(value, dict)
    elif value_kind == "image":
        valid = isinstance(value, (str, Path, Resource, dict))
    elif value_kind == "block":
        valid = isinstance(value, Block)
    elif value_kind == "block_sequence":
        valid = isinstance(value, (list, tuple)) and all(
            isinstance(item, Block) for item in value
        )
    if not valid:
        raise ContentError(
            f"[QG-CONTENT-SLOTS] Slot {slot_id!r} expected "
            f"{value_kind}, got {type(value).__name__}"
        )



def _realize_block(
    definition: BlockDefinition,
    context: dict[str, Any],
    graph: BlockGraph[BlockDefinition],
    project_root: Path,
    *,
    generated_value: str | None = None,
    transclusions: dict[str, TransclusionValue],
    bindings: dict[str, SlotBinding],
    objects: dict[str, Object],
    reference_targets: dict[str, ReferenceResolution],
) -> tuple[Block, Resource | None]:
    if definition.kind == "document":
        return (
            Block(
                definition.id,
                definition.id,
                definition.kind,
                definition.parent_id,
                definition.order,
            ),
            None,
        )
    if definition.transclusion is not None:
        target_key = definition.transclusion.canonical
        try:
            selected = transclusions[target_key]
        except KeyError as exc:
            if (
                isinstance(definition.transclusion, MaterialTarget)
                and definition.transclusion.projection is not None
            ):
                try:
                    fragment = transclusions[
                        definition.transclusion.fragment.canonical
                    ]
                except KeyError as fragment_exc:
                    raise ContentError(
                        "[QG-CONTENT-SOURCE-REFERENCE] unresolved source target "
                        f"{target_key!r} in Definition {definition.id!r}"
                    ) from fragment_exc
                selected = project_material_transclusion(
                    definition.transclusion,
                    fragment,
                )
            else:
                gate = (
                    "QG-CONTENT-SOURCE-REFERENCE"
                    if isinstance(definition.transclusion, MaterialTarget)
                    else "QG-CONTENT-TRANSCLUSION"
                )
                raise ContentError(
                    f"[{gate}] unresolved source target "
                    f"{target_key!r} in Definition {definition.id!r}"
                ) from exc
        target = selected.block
        if target.kind == "document":
            raise ContentError(
                "[QG-CONTENT-TRANSCLUSION] document roots cannot be transcluded"
            )
        resource: Resource | None = None
        resource_id: str | None = None
        if target.resource_id is not None:
            if selected.resource is None:
                raise ContentError(
                    "[QG-CONTENT-TRANSCLUSION] Media target "
                    f"{target_key!r} has no resolved Resource"
                )
            resource_id = f"resource:{definition.id}"
            resource = replace(selected.resource, id=resource_id)
        return (
            Block(
                id=definition.id,
                definition_id=definition.id,
                kind=target.kind,
                parent_id=definition.parent_id,
                order=definition.order,
                binding_ids=(),
                role=definition.role or target.role,
                text=target.text,
                language=target.language,
                depth=_outline_depth(definition, graph, realized_kind=target.kind),
                items=target.items,
                rows=target.rows,
                alt_text=target.alt_text,
                resource_id=resource_id,
                references=target.references,
                origin=selected.origin,
            ),
            resource,
        )
    def render(source: str) -> str:
        return source

    resolve_reference = _context_reference_resolver(
        context,
        bindings,
        objects,
        reference_targets,
    )
    resource: Resource | None = None
    resource_id: str | None = None
    alt_text = ""
    references: list[Reference] = []
    if definition.kind == "media":
        resource_id = f"resource:{definition.id}"
        parsed_alt = parse_inline_references(
            render(definition.alt_text),
            path="alt_text",
            resolve=resolve_reference,
        )
        alt_text = parsed_alt.text
        references.extend(parsed_alt.references)
        resource = _resolve_resource(
            resource_id,
            render(definition.resource_ref),
            project_root,
        )
    rendered_text = (
        generated_value or ""
        if definition.generation is not None
        else render(definition.text)
        if definition.text
        else ""
    )
    parsed_text = (
        InlineText(rendered_text)
        if definition.kind == "code"
        else parse_inline_references(rendered_text, resolve=resolve_reference)
    )
    references.extend(parsed_text.references)
    rendered_items = tuple(render(item) for item in definition.items)
    items: list[str] = []
    for index, item in enumerate(rendered_items):
        parsed_item = parse_inline_references(
            item,
            path=f"items.{index}",
            resolve=resolve_reference,
        )
        items.append(parsed_item.text)
        references.extend(parsed_item.references)
    rendered_rows = tuple(tuple(render(cell) for cell in row) for row in definition.rows)
    typed_table = None
    if definition.kind == "table" and not definition.literal and len(definition.rows) == 1 and len(definition.rows[0]) == 1:
        match = re.fullmatch(r"\[\[([A-Za-z_][A-Za-z0-9_.-]*)\]\]", definition.rows[0][0].strip())
        if match and match.group(1) in bindings and bindings[match.group(1)].value_kind == "table_model":
            typed_table = match.group(1)
            value = context[typed_table]
            if value and all(isinstance(row, dict) for row in value):
                keys = tuple(value[0])
                if any(tuple(row) != keys for row in value):
                    raise ContentError("[QG-CONTENT-TABLE] table records must have identical columns")
                value = [keys, *([row[key] for key in keys] for row in value)]
            if not value or not all(isinstance(row, (list, tuple)) for row in value):
                raise ContentError("[QG-CONTENT-TABLE] table_model must contain nonempty rows")
            width = len(value[0])
            if not width or any(len(row) != width for row in value):
                raise ContentError("[QG-CONTENT-TABLE] table_model rows must be rectangular")
            rendered_rows = tuple(tuple("" if cell is None else str(cell) for cell in row) for row in value)
    rows: list[tuple[str, ...]] = []
    for row_index, row in enumerate(rendered_rows):
        cells: list[str] = []
        for cell_index, cell in enumerate(row):
            if typed_table is not None:
                # Source values are literal cell data, never authoring instructions.
                linked = parse_inline_references(
                    f"[[{typed_table}|table]]", path=f"rows.{row_index}.{cell_index}",
                    resolve=resolve_reference,
                )
                cells.append(cell)
                references.extend(replace(ref, start=0, end=len(cell)) for ref in linked.references)
                continue
            parsed_cell = parse_inline_references(
                cell,
                path=f"rows.{row_index}.{cell_index}",
                resolve=resolve_reference,
            )
            cells.append(parsed_cell.text)
            references.extend(parsed_cell.references)
        rows.append(tuple(cells))
    return Block(
        id=definition.id,
        definition_id=definition.id,
        kind=definition.kind,  # type: ignore[arg-type]
        parent_id=definition.parent_id,
        order=definition.order,
        binding_ids=definition.slot_ids,
        role=definition.role,
        text=parsed_text.text,
        language=definition.language,
        depth=_outline_depth(definition, graph),
        items=tuple(items),
        rows=tuple(rows),
        alt_text=alt_text,
        resource_id=resource_id,
        references=tuple(references),
    ), resource



def _outline_depth(
    definition: BlockDefinition,
    graph: BlockGraph[BlockDefinition],
    *,
    realized_kind: ContentBlockKind | None = None,
) -> int:
    if (realized_kind or definition.kind) != "heading":
        return 0
    depth = 1
    parent_id = definition.parent_id
    while parent_id is not None and parent_id != graph.root_id:
        parent = graph.node(parent_id)
        if parent.kind == "heading":
            depth += 1
        parent_id = parent.parent_id
    return depth
