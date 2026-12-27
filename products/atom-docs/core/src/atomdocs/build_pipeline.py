"""Execute the complete local Ingestion → Data → Content → Publication build."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from atomdocs.analysis import (
    AnalysisInput,
    AnalysisSourceDocument,
    builtin_analysis_rules,
    run_static_analysis,
)
from atomdocs.build_context import (
    _draft_compilation_order,
    _policy_context,
    _required_transclusion_values,
    _structured_reference_targets,
    _transclusion_values,
)
from atomdocs.build_models import BuildResult, BuildSelection, DraftResult
from atomdocs.content import (
    Content,
    MaterialOrigin,
    Template,
    load_material_transclusions,
    load_template,
)
from atomdocs.content_incremental import compile_content_incremental
from atomdocs.content_artifact import content_artifact_document
from atomdocs.errors import (
    AnalysisError,
    AtomDocsError,
    ContentError,
    PolicyError,
    PresentationError,
)
from atomdocs.evidence import write_build_evidence
from atomdocs.fingerprints import fingerprint_value
from atomdocs.policy import PolicyResult, run_policy
from atomdocs.presentation import (
    LoweredContent,
    PresentationProfile,
    Renderer,
    TargetDocument,
    load_channels,
    load_profile,
    load_renderer,
    write_artifact,
)
from atomdocs.project import LoadedProject, load_project
from atomdocs.publication_incremental import compile_publication_incremental
from atomdocs.quality import QualityGateResult, QualityReport


def build(
    root: str | Path = ".",
    *,
    write_artifacts: bool = True,
    selection: BuildSelection | None = None,
) -> BuildResult:
    project = load_project(root)
    try:
        return _build_loaded_project(
            project,
            write_artifacts=write_artifacts,
            selection=selection or BuildSelection(),
        )
    except AtomDocsError as exc:
        if not hasattr(exc, "partial_project"):
            exc.partial_project = project
        raise


def _build_loaded_project(
    project: LoadedProject,
    *,
    write_artifacts: bool,
    selection: BuildSelection,
) -> BuildResult:
    gates = [
        *(
            QualityGateResult("QG-INGESTION-SOURCE", "ingestion", source.id)
            for dataset in project.datasets.values()
            for source in dataset.sources
        ),
        *(
            QualityGateResult("QG-INGESTION-CONNECTOR", "ingestion", run.id)
            for run in project.connector_runs.values()
        ),
        *(
            QualityGateResult(
                "QG-INGESTION-SEQUENCE",
                "ingestion",
                sequence.id,
            )
            for sequence in project.record_sequences.values()
        ),
        *(
            QualityGateResult("QG-DATA-CLASS", "data", object_id)
            for object_id in project.objects
        ),
    ]
    gates.append(
        QualityGateResult(
            "QG-DATA-OBJECT-GRAPH",
            "data",
            project.object_graph.fingerprint,
        )
    )
    empty_policy = PolicyResult(
        (),
        0,
        (),
        fingerprint_value([]),
    )
    content_spec = project.manifest.content
    draft_specs = content_spec.drafts
    entry_draft = content_spec.resolved_entry_draft()
    selected_draft_id = selection.draft_id or entry_draft
    if selected_draft_id not in draft_specs:
        raise ContentError(
            f"[QG-CONTENT-SELECTION] unknown Draft {selected_draft_id!r}"
        )
    draft_templates: dict[str, Template] = {}
    draft_slot_ids: dict[str, set[str]] = {}
    for draft_id, draft_spec in draft_specs.items():
        draft_template = load_template(
            content_spec,
            project.root,
            project.plugin.template_dirs,
            source=draft_spec.source,
        )
        draft_templates[draft_id] = draft_template
        draft_slot_ids[draft_id] = {slot.id for slot in draft_template.slots}
    draft_order = _draft_compilation_order(draft_templates)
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

    def draft_content_spec(draft_id: str):
        required_slots = draft_slot_ids[draft_id]
        return content_spec.model_copy(
            update={
                "slots": {
                    slot_id: binding
                    for slot_id, binding in content_spec.slots.items()
                    if slot_id in required_slots
                },
            }
        )

    preliminary: dict[str, Content] = {}
    incremental_executions = list(project.incremental_executions)
    for draft_id in draft_order:
        _, preliminary[draft_id], execution = compile_content_incremental(
            draft_content_spec(draft_id),
            project.objects,
            project.root,
            project.plugin.template_dirs,
            _policy_context(empty_policy),
            project.manifest.generators,
            {},
            draft_id=draft_id,
            phase="pre-policy",
            source=draft_specs[draft_id].source,
            template=draft_templates[draft_id],
            transclusions=_required_transclusion_values(
                draft_templates[draft_id],
                {
                    **material_transclusions,
                    **_transclusion_values(preliminary),
                },
            ),
            reference_targets=reference_targets,
            execute_generators=False,
        )
        incremental_executions.append(execution)
    draft_content = preliminary[selected_draft_id]
    try:
        policy = run_policy(
            project.root,
            project.objects,
            draft_content,
            project.plugin.policy_paths,
            project.manifest.policy,
        )
    except PolicyError as exc:
        exc.partial_project = project
        raise
    drafts: dict[str, DraftResult] = {}
    compiled_contents: dict[str, Content] = {}
    for draft_id in draft_order:
        draft_spec = draft_specs[draft_id]
        draft_template, compiled_draft, execution = compile_content_incremental(
            draft_content_spec(draft_id),
            project.objects,
            project.root,
            project.plugin.template_dirs,
            _policy_context(policy),
            project.manifest.generators,
            project.plugin.generators,
            draft_id=draft_id,
            phase="post-policy",
            source=draft_spec.source,
            template=draft_templates[draft_id],
            transclusions=_required_transclusion_values(
                draft_templates[draft_id],
                {
                    **material_transclusions,
                    **_transclusion_values(compiled_contents),
                },
            ),
            reference_targets=reference_targets,
        )
        incremental_executions.append(execution)
        compiled_contents[draft_id] = compiled_draft
        drafts[draft_id] = DraftResult(
            id=draft_id,
            title=draft_spec.title,
            title_translations=draft_spec.title_translations,
            folder=draft_spec.folder,
            order=draft_spec.order,
            template=draft_template,
            content=compiled_draft,
        )
        gates.extend(
            (
                QualityGateResult("QG-CONTENT-GRAPH", "composition", draft_id),
                QualityGateResult("QG-CONTENT-SLOTS", "composition", draft_id),
                QualityGateResult(
                    "QG-CONTENT-REALIZATION", "composition", compiled_draft.fingerprint
                ),
            )
        )
        gates.extend(
            QualityGateResult(
                (
                    "QG-CONTENT-SOURCE-REFERENCE"
                    if isinstance(block.origin, MaterialOrigin)
                    else "QG-CONTENT-TRANSCLUSION"
                ),
                "composition",
                f"{draft_id}:{block.id}",
            )
            for block in compiled_draft.blocks
            if block.origin is not None
        )
    template = drafts[selected_draft_id].template
    content = drafts[selected_draft_id].content
    gates.append(QualityGateResult("QG-CONTENT-POLICY", "composition", "project"))
    gates.extend(
        QualityGateResult(
            "QG-CONTENT-GENERATION",
            "composition",
            result.block_id,
        )
        for result in content.generation_results
    )

    try:
        source_documents = _analysis_source_documents(project)
        project_document = {
            "manifest": project.manifest.model_dump(
                mode="json",
                by_alias=True,
                exclude_none=True,
            ),
            "assets": [
                {
                    "id": asset.id,
                    "kind": asset.kind,
                    "fingerprint": asset.fingerprint,
                    "depends_on": asset.depends_on,
                    "used_by": asset.used_by,
                }
                for asset in project.asset_index.assets
            ],
        }
        records_document = {
            record_id: record.model_dump(mode="json")
            for record_id, record in sorted(project.records.items())
        }
        objects_document = {
            object_id: {
                "id": object_.id,
                "class_id": object_.class_.id,
                "fingerprint": object_.fingerprint,
                "properties": {
                    property_.field_id: property_.as_dict()
                    for property_ in object_.properties
                },
            }
            for object_id, object_ in sorted(project.objects.items())
        }
        content_document = content_artifact_document(content, project.root)
        drafts_document = {
            draft_id: content_artifact_document(draft.content, project.root)
            for draft_id, draft in sorted(drafts.items())
        }
        analysis = run_static_analysis(
            (*builtin_analysis_rules(), *project.plugin.analysis_rules),
            (
                AnalysisInput(
                    key="source-documents",
                    kind="source-documents",
                    fingerprint=fingerprint_value(
                        [document.fingerprint for document in source_documents]
                    ),
                    value=source_documents,
                ),
                AnalysisInput(
                    key="project",
                    kind="project",
                    fingerprint=fingerprint_value(project_document),
                    value=project_document,
                ),
                AnalysisInput(
                    key="records",
                    kind="records",
                    fingerprint=fingerprint_value(records_document),
                    value=records_document,
                ),
                AnalysisInput(
                    key="objects",
                    kind="objects",
                    fingerprint=fingerprint_value(objects_document),
                    value=objects_document,
                ),
                AnalysisInput(
                    key="content",
                    kind="content",
                    fingerprint=fingerprint_value(content_document),
                    value=content_document,
                ),
                AnalysisInput(
                    key="drafts",
                    kind="drafts",
                    fingerprint=fingerprint_value(drafts_document),
                    value=drafts_document,
                ),
            ),
            levels=project.manifest.analysis.rules,
            cache_root=project.root / ".atomdocs" / "cache" / "v1" / "analysis",
        )
    except ValueError as exc:
        raise AnalysisError(
            f"[QG-STATIC-ANALYSIS] invalid Analysis configuration: {exc}",
            phase="static-analysis",
            details={"reason": str(exc)},
        ) from exc
    gates.extend(
        QualityGateResult("QG-STATIC-ANALYSIS", "composition", rule_id)
        for rule_id in analysis.rules
    )
    if not analysis.passed:
        error = AnalysisError(
            "[QG-STATIC-ANALYSIS] static analysis emitted blocking diagnostics",
            phase="static-analysis",
            details={"analysis_fingerprint": analysis.fingerprint},
        )
        error.diagnostic_instances = analysis.diagnostics
        error.partial_project = project
        raise error

    channels = load_channels(project.manifest.channels)
    gates.extend(
        QualityGateResult("QG-PRESENTATION-CHANNEL", "publication", channel_id)
        for channel_id in channels
    )
    selected_profile_ids = selection.profile_ids
    if selection.channel_id is not None:
        try:
            channel = channels[selection.channel_id]
        except KeyError as exc:
            raise PresentationError(
                f"[QG-PRESENTATION-CHANNEL] unknown Channel {selection.channel_id!r}"
            ) from exc
        if selected_profile_ids:
            outside_channel = set(selected_profile_ids) - set(channel.presentation_ids)
            if outside_channel:
                raise PresentationError(
                    "[QG-PRESENTATION-CHANNEL] selected Profiles are not available "
                    f"in Channel {selection.channel_id!r}: {sorted(outside_channel)}"
                )
        else:
            selected_profile_ids = channel.presentation_ids
    if not selected_profile_ids:
        selected_profile_ids = tuple(project.manifest.presentations)
    unknown_profiles = set(selected_profile_ids) - set(project.manifest.presentations)
    if unknown_profiles:
        raise PresentationError(
            "[QG-PRESENTATION-PROFILE] unknown selected Profiles: "
            f"{sorted(unknown_profiles)}"
        )

    pending: dict[
        str,
        tuple[Renderer, PresentationProfile, LoweredContent, TargetDocument],
    ] = {}
    for profile_id in selected_profile_ids:
        spec = project.manifest.presentations[profile_id]
        profile = load_profile(
            profile_id,
            spec,
            project.manifest.style_architectures[spec.style_architecture],
            project.root,
        )
        renderer = load_renderer(profile.renderer)
        try:
            lowered, target, execution = compile_publication_incremental(
                content,
                profile,
                renderer,
                project.root,
                selection.publication_metadata,
            )
        except PresentationError as exc:
            if str(exc).startswith("[QG-"):
                raise
            raise PresentationError(
                f"[QG-PRESENTATION-RENDER] Profile {profile_id!r} failed: {exc}"
            ) from exc
        incremental_executions.append(execution)
        gates.append(
            QualityGateResult("QG-PRESENTATION-CAPABILITY", "publication", profile_id)
        )
        gates.append(
            QualityGateResult(
                "QG-PRESENTATION-LOWERING",
                "publication",
                profile_id,
            )
        )
        gates.append(
            QualityGateResult("QG-PRESENTATION-TARGET", "publication", profile_id)
        )
        pending[profile_id] = (renderer, profile, lowered, target)

    targets = {
        profile_id: target
        for profile_id, (_, _, _, target) in pending.items()
    }
    lowerings = {
        profile_id: lowered
        for profile_id, (_, _, lowered, _) in pending.items()
    }
    artifacts = (
        {
            profile_id: write_artifact(
                content,
                profile,
                renderer,
                target,
                lowered,
            )
            for profile_id, (
                renderer,
                profile,
                lowered,
                target,
            ) in pending.items()
        }
        if write_artifacts
        else {}
    )
    result = BuildResult(
        project=project,
        template=template,
        content=content,
        entry_draft=entry_draft,
        drafts=drafts,
        policy=policy,
        analysis=analysis,
        quality=QualityReport(tuple(gates)),
        channels=channels,
        lowerings=lowerings,
        targets=targets,
        artifacts=artifacts,
        selected_draft_id=selected_draft_id,
        selected_channel_id=selection.channel_id,
        selected_profile_ids=selected_profile_ids,
        incremental_executions=tuple(incremental_executions),
    )
    if write_artifacts:
        result = replace(result, bundle=write_build_evidence(result))
    return result


def _analysis_source_documents(
    project: LoadedProject,
) -> tuple[AnalysisSourceDocument, ...]:
    content = project.manifest.content
    relative_paths = {
        *(spec.source for spec in content.drafts.values()),
        *(spec.source for spec in content.templates.values()),
        *(spec.content for spec in content.materials.values()),
    }
    documents: list[AnalysisSourceDocument] = []
    for relative in sorted(relative_paths):
        path = (project.root / relative).resolve()
        if (
            not path.is_relative_to(project.root)
            or not path.is_file()
            or path.suffix.casefold() not in {".md", ".markdown", ".rst", ".txt"}
        ):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        documents.append(AnalysisSourceDocument.create(relative, text))
    return tuple(documents)


def validate(
    root: str | Path = ".",
    *,
    selection: BuildSelection | None = None,
) -> BuildResult:
    """Compile and render the selected outputs without writing formal Artifacts."""

    return build(root, write_artifacts=False, selection=selection)


def _compile_draft_only(project: LoadedProject, draft_id: str) -> Content:
    """Compile one draft's Content (pre-policy) to obtain its deterministic fingerprint."""

    content_spec = project.manifest.content
    draft_specs = content_spec.drafts
    if draft_id not in draft_specs:
        raise ContentError(f"[QG-CONTENT-SELECTION] unknown Draft {draft_id!r}")
    empty_policy = PolicyResult((), 0, (), fingerprint_value([]))
    draft_templates: dict[str, Template] = {}
    draft_slot_ids: dict[str, set[str]] = {}
    for did, draft_spec in draft_specs.items():
        tpl = load_template(
            content_spec,
            project.root,
            project.plugin.template_dirs,
            source=draft_spec.source,
        )
        draft_templates[did] = tpl
        draft_slot_ids[did] = {slot.id for slot in tpl.slots}
    draft_order = _draft_compilation_order(draft_templates)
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
    preliminary: dict[str, Content] = {}
    for did in draft_order:
        required_slots = draft_slot_ids[did]
        scoped_spec = content_spec.model_copy(
            update={
                "slots": {
                    slot_id: binding
                    for slot_id, binding in content_spec.slots.items()
                    if slot_id in required_slots
                },
            }
        )
        _, preliminary[did], _ = compile_content_incremental(
            scoped_spec,
            project.objects,
            project.root,
            project.plugin.template_dirs,
            _policy_context(empty_policy),
            project.manifest.generators,
            {},
            draft_id=did,
            phase="pre-policy",
            source=draft_specs[did].source,
            template=draft_templates[did],
            transclusions=_required_transclusion_values(
                draft_templates[did],
                {
                    **material_transclusions,
                    **_transclusion_values(preliminary),
                },
            ),
            reference_targets=reference_targets,
            execute_generators=False,
        )
    return preliminary[draft_id]
