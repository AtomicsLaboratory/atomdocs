"""Compile a Template definition graph into immutable Content."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from atomdocs.content_references import (
    InlineText,
    Reference,
    ReferenceKind,
    ReferenceResolution,
    ReferenceTargetKind,
    parse_inline_references,
)
from atomdocs.content_models import (
    Block,
    BlockDefinition,
    BlockGraph,
    BlockOrigin,
    BlockTarget,
    Content,
    ContentBlockKind,
    ContextProvider,
    DefinitionBlockKind,
    ExcludeDocumentKind,
    MaterialOrigin,
    MaterialTableCell,
    MaterialTarget,
    MaterialTextSpan,
    OutlineEntry,
    RealizationMode,
    Resource,
    Slot,
    SlotBinding,
    Template,
    TransclusionTarget,
    TransclusionValue,
    _InputBlock,
    origin_value,
    parse_transclusion_target,
)
from atomdocs.contracts import ContentSpec, GeneratorSpec
from atomdocs.data import Object
from atomdocs.generation import (
    ContentGenerator,
    GenerationRequest,
)


def load_material_transclusions(
    spec: ContentSpec,
    project_root: Path,
    source_fingerprints: dict[tuple[str, str], str],
) -> dict[str, TransclusionValue]:
    """Compile governed Material Markdown into stable, read-only Fragments."""

    from atomdocs.content_materials import load_material_transclusions as load_materials

    return load_materials(spec, project_root, source_fingerprints)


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

    from atomdocs.content_compiler import compile_content as compile_draft

    return compile_draft(
        spec,
        objects,
        project_root,
        template_dirs,
        context_providers,
        generator_specs,
        generators,
        source=source,
        template=template,
        transclusions=transclusions,
        reference_targets=reference_targets,
        execute_generators=execute_generators,
        generation_requests=generation_requests,
        target_generation_block_id=target_generation_block_id,
    )


def load_template(
    spec: ContentSpec,
    project_root: Path,
    template_dirs: tuple[Path, ...],
    *,
    source: str | None = None,
    segment_registry: dict[str, Any] | None = None,
) -> Template:
    from atomdocs.content_templates import load_template as load_template_source

    return load_template_source(
        spec,
        project_root,
        template_dirs,
        source=source,
        segment_registry=segment_registry,
    )


def template_tree_document(template: Template) -> dict[str, Any]:
    """Return a source-level Block Tree document suitable for Studio editing."""

    from atomdocs.content_tree import template_tree_document as serialize_tree

    return serialize_tree(template)


def render_block_tree_markdown(document: dict[str, Any]) -> str:
    """Render a source-level Block Tree as author-facing Markdown."""

    from atomdocs.content_tree import render_block_tree_markdown as render_tree

    return render_tree(document)


def update_block_tree_from_markdown(
    document: dict[str, Any],
    source: str,
    segment_registry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reconcile edited Markdown with a Block Tree while preserving identities."""

    from atomdocs.content_tree import update_block_tree_from_markdown as update_tree

    return update_tree(document, source, segment_registry)
