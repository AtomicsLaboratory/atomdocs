"""Incremental execution boundary for Template-to-Content compilation."""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

from atomdocs.content_artifact import (
    content_artifact_document,
    content_from_artifact,
)
from atomdocs.content_compiler import compile_content
from atomdocs.content_models import (
    Content,
    ContextProvider,
    Template,
    TransclusionValue,
)
from atomdocs.content_references import ReferenceResolution
from atomdocs.contracts import ContentSpec, GeneratorSpec
from atomdocs.data_models import Object
from atomdocs.errors import ContentError
from atomdocs.fingerprints import fingerprint_bytes, fingerprint_value
from atomdocs.generation import ContentGenerator
from atomdocs.incremental import (
    BuildArtifact,
    BuildNode,
    IncrementalExecution,
    IncrementalExecutor,
    project_artifact_store,
)
from atomdocs.template_artifact import (
    template_artifact_document,
    template_from_artifact,
)


def compile_content_incremental(
    spec: ContentSpec,
    objects: dict[str, Object],
    project_root: Path,
    template_dirs: tuple[Path, ...],
    context_providers: dict[str, ContextProvider] | None = None,
    generator_specs: dict[str, GeneratorSpec] | None = None,
    generators: dict[str, ContentGenerator] | None = None,
    *,
    draft_id: str,
    phase: str,
    source: str,
    template: Template,
    transclusions: dict[str, TransclusionValue] | None = None,
    reference_targets: dict[str, ReferenceResolution] | None = None,
    execute_generators: bool = True,
) -> tuple[Template, Content, IncrementalExecution]:
    """Compile or hydrate one Draft Content Graph from explicit IR dependencies."""

    providers = context_providers or {}
    selected_transclusions = transclusions or {}
    selected_references = reference_targets or {}
    selected_generators = generators or {}
    input_artifact = BuildArtifact.input(
        key=f"content-input:{phase}:{draft_id}",
        kind="content-compilation-input",
        payload={
            "template": {
                "id": template.id,
                "version": template.version,
                "fingerprint": fingerprint_value(template_artifact_document(template)),
            },
            "objects": [
                {"id": object_id, "fingerprint": object_.fingerprint}
                for object_id, object_ in sorted(objects.items())
            ],
            "context_providers": [
                {"id": provider_id, "fingerprint": provider.fingerprint}
                for provider_id, provider in sorted(providers.items())
            ],
            "transclusions": [
                {
                    "target": target,
                    "content_fingerprint": value.content_fingerprint,
                    "block_id": value.block.id,
                    "resource_fingerprint": (
                        value.resource.fingerprint if value.resource is not None else None
                    ),
                }
                for target, value in sorted(selected_transclusions.items())
            ],
            "reference_targets": [
                {"target": target, "fingerprint": value.fingerprint}
                for target, value in sorted(selected_references.items())
            ],
            "media_resources": _media_resource_fingerprints(template, project_root),
            "generator_implementations": [
                {
                    "id": generator_id,
                    "fingerprint": _callable_fingerprint(generator),
                }
                for generator_id, generator in sorted(selected_generators.items())
            ],
        },
    )
    node_key = f"content-graph:{phase}:{draft_id}"
    execution = IncrementalExecutor(
        project_artifact_store(project_root, "content")
    ).execute(
        (
            BuildNode(
                key=node_key,
                kind="content-block-graph",
                producer="atomdocs.content-compiler",
                producer_version="2",
                dependencies=(input_artifact.key,),
                configuration={
                    "content": spec.model_dump(mode="json"),
                    "generators": {
                        generator_id: value.model_dump(mode="json")
                        for generator_id, value in sorted((generator_specs or {}).items())
                    },
                    "execute_generators": execute_generators,
                },
                action=lambda _dependencies: _compile_document(
                    spec,
                    objects,
                    project_root,
                    template_dirs,
                    providers,
                    generator_specs,
                    selected_generators,
                    source,
                    template,
                    selected_transclusions,
                    selected_references,
                    execute_generators,
                ),
            ),
        ),
        inputs=(input_artifact,),
        targets=(node_key,),
    )
    payload = execution.artifact(node_key).payload
    if not isinstance(payload, dict):
        raise ContentError("[QG-CONTENT-GRAPH] cached Content Artifact is invalid")
    raw_template = payload.get("template")
    raw_content = payload.get("content")
    if not isinstance(raw_template, dict) or not isinstance(raw_content, dict):
        raise ContentError("[QG-CONTENT-GRAPH] cached Content Artifact is invalid")
    try:
        return (
            template_from_artifact(raw_template),
            content_from_artifact(raw_content, project_root),
            execution,
        )
    except ValueError as exc:
        raise ContentError(
            f"[QG-CONTENT-GRAPH] cached Content Artifact is invalid: {exc}"
        ) from exc


def _compile_document(
    spec: ContentSpec,
    objects: dict[str, Object],
    project_root: Path,
    template_dirs: tuple[Path, ...],
    context_providers: dict[str, ContextProvider],
    generator_specs: dict[str, GeneratorSpec] | None,
    generators: dict[str, ContentGenerator],
    source: str,
    template: Template,
    transclusions: dict[str, TransclusionValue],
    reference_targets: dict[str, ReferenceResolution],
    execute_generators: bool,
) -> dict[str, Any]:
    compiled_template, content = compile_content(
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
    )
    return {
        "template": template_artifact_document(compiled_template),
        "content": content_artifact_document(content, project_root),
    }


def _media_resource_fingerprints(
    template: Template,
    project_root: Path,
) -> list[dict[str, str]]:
    selected: list[dict[str, str]] = []
    for definition in template.graph.nodes:
        reference = definition.resource_ref.strip()
        if not reference or "[[" in reference:
            continue
        path = (project_root / reference).resolve()
        if path.is_relative_to(project_root.resolve()) and path.is_file():
            selected.append(
                {
                    "path": path.relative_to(project_root).as_posix(),
                    "fingerprint": fingerprint_bytes(path.read_bytes()),
                }
            )
    return selected


def _callable_fingerprint(value: object) -> str:
    try:
        source = inspect.getsource(value)
    except (OSError, TypeError):
        source = repr(value)
    return fingerprint_value(
        {
            "module": getattr(value, "__module__", ""),
            "name": getattr(value, "__qualname__", repr(value)),
            "source": source,
        }
    )
