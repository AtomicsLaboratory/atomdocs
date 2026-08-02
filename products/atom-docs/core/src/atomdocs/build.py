"""The complete local Ingestion → Data → Content → Presentation pipeline."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from atomdocs.content import (
    BlockOrigin,
    BlockTarget,
    Content,
    ContextProvider,
    MaterialOrigin,
    ReferenceResolution,
    Template,
    TransclusionValue,
    compile_content,
    load_material_transclusions,
    load_template,
)
from atomdocs.data import Object
from atomdocs.errors import AtomDocsError, ContentError, PolicyError, PresentationError
from atomdocs.evidence import BuildEvidenceBundle, write_build_evidence
from atomdocs.fingerprints import fingerprint_value
from atomdocs.policy import PolicyResult, run_policy
from atomdocs.presentation import (
    Artifact,
    LoweredContent,
    PresentationProfile,
    RenderRequest,
    Renderer,
    TargetChannel,
    TargetDocument,
    load_channels,
    lower_content,
    load_profile,
    load_renderer,
    validate_renderer,
    validate_target_document,
    write_artifact,
)
from atomdocs.project import LoadedProject, load_project
from atomdocs.quality import QualityGateResult, QualityReport


@dataclass(frozen=True, slots=True)
class DraftResult:
    id: str
    title: str
    title_translations: dict[str, str]
    folder: str
    order: int
    template: Template
    content: Content


@dataclass(frozen=True, slots=True)
class BuildResult:
    project: LoadedProject
    template: Template
    content: Content
    entry_draft: str
    drafts: dict[str, DraftResult]
    policy: PolicyResult
    quality: QualityReport
    channels: dict[str, TargetChannel]
    lowerings: dict[str, LoweredContent]
    targets: dict[str, TargetDocument]
    artifacts: dict[str, Artifact]
    selected_draft_id: str
    selected_channel_id: str | None
    selected_profile_ids: tuple[str, ...]
    bundle: BuildEvidenceBundle | None = None

    @property
    def objects(self) -> dict[str, Object]:
        return self.project.objects

    @property
    def instances(self) -> dict[str, Object]:
        """Compatibility view; new code should use ``objects``."""

        return self.objects


@dataclass(frozen=True, slots=True)
class BuildSelection:
    """Ephemeral selection for compiling one Draft to chosen outputs."""

    draft_id: str | None = None
    channel_id: str | None = None
    profile_ids: tuple[str, ...] = ()
    publication_metadata: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        keys = [key for key, _ in self.publication_metadata]
        if (
            any(
                not key.strip() or not value.strip()
                for key, value in self.publication_metadata
            )
            or len(set(keys)) != len(keys)
        ):
            raise ValueError(
                "Publication Metadata keys and values must be non-empty and keys unique"
            )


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
    for draft_id in draft_order:
        _, preliminary[draft_id] = compile_content(
            draft_content_spec(draft_id),
            project.objects,
            project.root,
            project.plugin.template_dirs,
            _policy_context(empty_policy),
            source=draft_specs[draft_id].source,
            template=draft_templates[draft_id],
            transclusions={
                **material_transclusions,
                **_transclusion_values(preliminary),
            },
            reference_targets=reference_targets,
            execute_generators=False,
        )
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
        draft_template, compiled_draft = compile_content(
            draft_content_spec(draft_id),
            project.objects,
            project.root,
            project.plugin.template_dirs,
            _policy_context(policy),
            project.manifest.generators,
            project.plugin.generators,
            source=draft_spec.source,
            template=draft_templates[draft_id],
            transclusions={
                **material_transclusions,
                **_transclusion_values(compiled_contents),
            },
            reference_targets=reference_targets,
        )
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
        profile = load_profile(profile_id, spec, project.root)
        renderer = load_renderer(profile.renderer)
        validate_renderer(content, profile, renderer)
        gates.append(
            QualityGateResult("QG-PRESENTATION-CAPABILITY", "publication", profile_id)
        )
        lowered = lower_content(content, profile)
        gates.append(
            QualityGateResult(
                "QG-PRESENTATION-LOWERING",
                "publication",
                profile_id,
            )
        )
        try:
            target = renderer.render(
                RenderRequest(
                    content,
                    profile,
                    project.root,
                    lowered,
                    selection.publication_metadata,
                )
            )
        except PresentationError as exc:
            if str(exc).startswith("[QG-"):
                raise
            raise PresentationError(
                f"[QG-PRESENTATION-RENDER] Profile {profile_id!r} failed: {exc}"
            ) from exc
        validate_target_document(
            profile,
            target,
            lowered,
            selection.publication_metadata,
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
        quality=QualityReport(tuple(gates)),
        channels=channels,
        lowerings=lowerings,
        targets=targets,
        artifacts=artifacts,
        selected_draft_id=selected_draft_id,
        selected_channel_id=selection.channel_id,
        selected_profile_ids=selected_profile_ids,
    )
    if write_artifacts:
        result = replace(result, bundle=write_build_evidence(result))
    return result


def validate(
    root: str | Path = ".",
    *,
    selection: BuildSelection | None = None,
) -> BuildResult:
    """Compile and render the selected outputs without writing formal Artifacts."""

    return build(root, write_artifacts=False, selection=selection)


def _draft_compilation_order(
    templates: dict[str, Template],
) -> tuple[str, ...]:
    """Validate cross-Draft Block targets and return dependency-first order."""

    dependencies: dict[str, set[str]] = {draft_id: set() for draft_id in templates}
    for draft_id, template in templates.items():
        for definition in template.graph.nodes:
            target = definition.transclusion
            if target is None or not isinstance(target, BlockTarget):
                continue
            if target.draft_id == draft_id:
                raise ContentError(
                    "[QG-CONTENT-TRANSCLUSION] V1 requires a target in another "
                    f"Draft; {target.canonical!r} is local to {draft_id!r}"
                )
            target_template = templates.get(target.draft_id)
            if target_template is None:
                raise ContentError(
                    "[QG-CONTENT-TRANSCLUSION] target Draft not found: "
                    f"{target.draft_id!r}"
                )
            try:
                target_definition = target_template.graph.node(target.block_id)
            except KeyError as exc:
                raise ContentError(
                    "[QG-CONTENT-TRANSCLUSION] target Block not found: "
                    f"{target.canonical!r}"
                ) from exc
            if target_definition.kind == "document":
                raise ContentError(
                    "[QG-CONTENT-TRANSCLUSION] document roots cannot be transcluded"
                )
            if target_definition.generation is not None:
                raise ContentError(
                    "[QG-CONTENT-TRANSCLUSION] V1 cannot target a Generated Block: "
                    f"{target.canonical!r}"
                )
            dependencies[draft_id].add(target.draft_id)

    ordered: list[str] = []
    visiting: list[str] = []
    visited: set[str] = set()

    def visit(draft_id: str) -> None:
        if draft_id in visited:
            return
        if draft_id in visiting:
            start = visiting.index(draft_id)
            cycle = [*visiting[start:], draft_id]
            raise ContentError(
                "[QG-CONTENT-TRANSCLUSION] cyclic Draft dependency: "
                + " -> ".join(cycle)
            )
        visiting.append(draft_id)
        for dependency in sorted(dependencies[draft_id]):
            visit(dependency)
        visiting.pop()
        visited.add(draft_id)
        ordered.append(draft_id)

    for draft_id in templates:
        visit(draft_id)
    return tuple(ordered)


def _transclusion_values(
    contents: dict[str, Content],
) -> dict[str, TransclusionValue]:
    values: dict[str, TransclusionValue] = {}
    for draft_id, content in contents.items():
        for block in content.blocks:
            target = BlockTarget(draft_id=draft_id, block_id=block.id)
            resource = (
                content.resource(block.resource_id)
                if block.resource_id is not None
                else None
            )
            values[target.canonical] = TransclusionValue(
                target=target,
                block=block,
                content_fingerprint=content.fingerprint,
                resource=resource,
                origin=BlockOrigin(
                    draft_id=draft_id,
                    block_id=block.id,
                    content_fingerprint=content.fingerprint,
                ),
            )
    return values


def _policy_context(policy: PolicyResult) -> dict[str, ContextProvider]:
    return {
        "policy_diagnostics": ContextProvider(
            id="policy",
            kind="diagnostic-instances",
            value=policy.as_context(),
            fingerprint=policy.fingerprint,
        )
    }


def _structured_reference_targets(
    project: LoadedProject,
) -> dict[str, ReferenceResolution]:
    """Expose definition- and value-layer identities to Content references."""

    targets: dict[str, ReferenceResolution] = {}
    class_domains = {
        class_id: project.plugin.domain_for_class(class_id)
        for class_id in project.classes
    }
    for domain in project.plugin.domain_definitions():
        targets[f"domain:{domain.id}"] = ReferenceResolution(
            value=domain.label,
            kind="domain",
            id=f"domain:{domain.id}",
            fingerprint=fingerprint_value(
                {
                    "plugin_id": project.plugin.id,
                    "domain_id": domain.id,
                    "label": domain.label,
                    "description": domain.description,
                }
            ),
            lineage=(("plugin_id", project.plugin.id),),
        )
    for class_id, class_ in project.classes.items():
        domain_id = class_domains[class_id]
        targets[f"class:{class_id}"] = ReferenceResolution(
            value=class_.label or class_id,
            kind="class",
            id=f"class:{class_id}",
            fingerprint=class_.fingerprint,
            lineage=(
                ("plugin_id", project.plugin.id),
                ("domain_id", domain_id),
                ("class_id", class_id),
            ),
        )
        for field in class_.fields:
            targets[f"field:{class_id}#{field.id}"] = ReferenceResolution(
                value=field.label or field.id,
                kind="field",
                id=f"field:{class_id}#{field.id}",
                fingerprint=field.fingerprint,
                lineage=(
                    ("plugin_id", project.plugin.id),
                    ("domain_id", domain_id),
                    ("class_id", class_id),
                    ("field_id", field.id),
                ),
            )
    for object_ in project.objects.values():
        targets[f"object:{object_.id}"] = ReferenceResolution(
            value=object_.as_context(),
            kind="object",
            id=f"object:{object_.id}",
            fingerprint=object_.fingerprint,
            lineage=(
                ("class_id", object_.class_.id),
                ("object_id", object_.id),
                ("record_id", object_.record_id),
                ("connector_run_id", object_.connector_run_id or ""),
                ("source_refs", ",".join(object_.source_refs)),
                ("source_locators", ",".join(object_.source_locators)),
            ),
        )
        for property_ in object_.properties:
            targets[property_.id] = ReferenceResolution(
                value=property_.value,
                kind="property",
                id=property_.id,
                fingerprint=property_.fingerprint,
                lineage=(
                    ("class_id", property_.class_id),
                    ("field_id", property_.field_id),
                    ("field_fingerprint", property_.field.fingerprint),
                    ("object_id", property_.object_id),
                    ("record_id", property_.record_id),
                    ("connector_run_id", property_.connector_run_id or ""),
                    ("source_refs", ",".join(property_.source_refs)),
                    ("source_locators", ",".join(property_.source_locators)),
                    (
                        "source_fingerprints",
                        ",".join(
                            f"{source_id}={fingerprint}"
                            for source_id, fingerprint
                            in property_.source_fingerprints
                        ),
                    ),
                ),
            )
    return targets
