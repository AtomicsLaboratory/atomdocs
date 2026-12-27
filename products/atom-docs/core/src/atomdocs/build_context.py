"""Resolve Draft dependencies, transclusions, Policy context, and references."""

from __future__ import annotations

from atomdocs.content_models import (
    BlockOrigin,
    BlockTarget,
    Content,
    ContextProvider,
    MaterialTarget,
    Template,
    TransclusionValue,
)
from atomdocs.content_references import ReferenceResolution
from atomdocs.errors import ContentError
from atomdocs.fingerprints import fingerprint_value
from atomdocs.policy import PolicyResult
from atomdocs.project import LoadedProject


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


def _required_transclusion_values(
    template: Template,
    available: dict[str, TransclusionValue],
) -> dict[str, TransclusionValue]:
    """Project only the explicit source dependencies of one Draft graph."""

    selected: dict[str, TransclusionValue] = {}
    for definition in template.graph.nodes:
        target = definition.transclusion
        if target is None:
            continue
        key = target.canonical
        if key in available:
            selected[key] = available[key]
            continue
        if isinstance(target, MaterialTarget) and target.projection is not None:
            fragment_key = target.fragment.canonical
            if fragment_key in available:
                selected[fragment_key] = available[fragment_key]
    return selected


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
