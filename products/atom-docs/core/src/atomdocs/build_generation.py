"""Prepare closed Generated Block requests without provider execution."""

from __future__ import annotations

from pathlib import Path

from atomdocs.build_context import (
    _draft_compilation_order,
    _policy_context,
    _structured_reference_targets,
    _transclusion_values,
)
from atomdocs.build_models import PreparedGeneration
from atomdocs.content import (
    Content,
    Template,
    compile_content,
    load_material_transclusions,
    load_template,
)
from atomdocs.errors import AtomDocsError, ContentError
from atomdocs.fingerprints import fingerprint_value
from atomdocs.generation import GenerationRequest
from atomdocs.policy import PolicyResult, run_policy
from atomdocs.project import LoadedProject, load_project


def prepare_generation(
    root: str | Path,
    *,
    draft_id: str,
    block_id: str,
) -> PreparedGeneration:
    """Prepare one Generated Block Candidate request without network access."""

    project = load_project(root)
    try:
        return _prepare_generation_loaded(
            project,
            draft_id=draft_id,
            block_id=block_id,
        )
    except AtomDocsError as exc:
        if not hasattr(exc, "partial_project"):
            exc.partial_project = project
        raise


def _prepare_generation_loaded(
    project: LoadedProject,
    *,
    draft_id: str,
    block_id: str,
) -> PreparedGeneration:
    content_spec = project.manifest.content
    draft_specs = content_spec.drafts
    if draft_id not in draft_specs:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] unknown Draft {draft_id!r}"
        )
    draft_templates: dict[str, Template] = {}
    draft_slot_ids: dict[str, set[str]] = {}
    for selected_draft_id, draft_spec in draft_specs.items():
        template = load_template(
            content_spec,
            project.root,
            project.plugin.template_dirs,
            source=draft_spec.source,
        )
        draft_templates[selected_draft_id] = template
        draft_slot_ids[selected_draft_id] = {slot.id for slot in template.slots}
    target_definition = next(
        (
            definition
            for definition in draft_templates[draft_id].graph.nodes
            if definition.id == block_id
        ),
        None,
    )
    if target_definition is None or target_definition.generation is None:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Model Generated Block not found: "
            f"{draft_id!r}#{block_id!r}"
        )
    order = _draft_compilation_order(draft_templates)
    material_transclusions = load_material_transclusions(
        content_spec,
        project.root,
        {
            (dataset.id, source.id): source.fingerprint
            for dataset in project.datasets.values()
            for source in dataset.sources
        },
    )
    reference_targets = _structured_reference_targets(project)
    unused_bindings = set(content_spec.slots) - set().union(*draft_slot_ids.values())
    if unused_bindings:
        raise ContentError(
            "[QG-CONTENT-SLOTS] slot bindings target variables absent from "
            f"every Draft: {sorted(unused_bindings)}"
        )

    def selected_spec(selected_draft_id: str):
        required_slots = draft_slot_ids[selected_draft_id]
        return content_spec.model_copy(
            update={
                "slots": {
                    slot_id: binding
                    for slot_id, binding in content_spec.slots.items()
                    if slot_id in required_slots
                }
            }
        )

    empty_policy = PolicyResult((), 0, (), fingerprint_value([]))
    preliminary: dict[str, Content] = {}
    for selected_draft_id in order:
        _, preliminary[selected_draft_id] = compile_content(
            selected_spec(selected_draft_id),
            project.objects,
            project.root,
            project.plugin.template_dirs,
            _policy_context(empty_policy),
            project.manifest.generators,
            source=draft_specs[selected_draft_id].source,
            template=draft_templates[selected_draft_id],
            transclusions={
                **material_transclusions,
                **_transclusion_values(preliminary),
            },
            reference_targets=reference_targets,
            execute_generators=False,
        )
    policy = run_policy(
        project.root,
        project.objects,
        preliminary[draft_id],
        project.plugin.policy_paths,
        project.manifest.policy,
    )
    requests: list[GenerationRequest] = []
    compiled: dict[str, Content] = {}
    for selected_draft_id in order:
        _, compiled[selected_draft_id] = compile_content(
            selected_spec(selected_draft_id),
            project.objects,
            project.root,
            project.plugin.template_dirs,
            _policy_context(policy),
            project.manifest.generators,
            project.plugin.generators,
            source=draft_specs[selected_draft_id].source,
            template=draft_templates[selected_draft_id],
            transclusions={
                **material_transclusions,
                **_transclusion_values(compiled),
            },
            reference_targets=reference_targets,
            generation_requests=requests if selected_draft_id == draft_id else None,
            target_generation_block_id=(
                block_id if selected_draft_id == draft_id else None
            ),
        )
        if selected_draft_id == draft_id:
            break
    if len(requests) != 1:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] failed to prepare exactly one request for "
            f"{draft_id!r}#{block_id!r}"
        )
    return PreparedGeneration(
        project=project,
        draft_id=draft_id,
        block_id=block_id,
        declaration=target_definition.generation,
        request=requests[0],
    )
