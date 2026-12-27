"""Incremental lowering and Renderer execution for Publication artifacts."""

from __future__ import annotations

import base64
import inspect
from pathlib import Path
from typing import Any

from atomdocs.content_models import Content
from atomdocs.errors import PresentationError
from atomdocs.fingerprints import fingerprint_value
from atomdocs.incremental import (
    BuildArtifact,
    BuildNode,
    IncrementalExecution,
    IncrementalExecutor,
    project_artifact_store,
)
from atomdocs.presentation_lowering import RenderRequest, lower_content
from atomdocs.presentation_models import (
    LoweredBlock,
    LoweredContent,
    PresentationProfile,
    Renderer,
    TargetDocument,
)
from atomdocs.presentation_rendering import (
    validate_renderer,
    validate_target_document,
)


def compile_publication_incremental(
    content: Content,
    profile: PresentationProfile,
    renderer: Renderer,
    project_root: Path,
    publication_metadata: tuple[tuple[str, str], ...],
) -> tuple[LoweredContent, TargetDocument, IncrementalExecution]:
    """Lower and render one Profile, hydrating clean outputs from local CAS."""

    validate_renderer(content, profile, renderer)
    input_artifact = BuildArtifact.input(
        key=f"publication-input:{profile.id}",
        kind="publication-input",
        payload={
            "content_fingerprint": content.fingerprint,
            "resource_fingerprints": [
                resource.fingerprint for resource in content.resources
            ],
            "profile_fingerprint": profile.fingerprint,
            "template_fingerprint": profile.template_fingerprint,
            "renderer": {
                "name": renderer.name,
                "version": renderer.version,
                "implementation_fingerprint": _renderer_fingerprint(renderer),
            },
            "publication_metadata": publication_metadata,
        },
    )
    node_key = f"target-document:{profile.id}"
    execution = IncrementalExecutor(
        project_artifact_store(project_root, "publication")
    ).execute(
        (
            BuildNode(
                key=node_key,
                kind="target-document",
                producer=f"atomdocs.renderer:{renderer.name}",
                producer_version=renderer.version,
                dependencies=(input_artifact.key,),
                configuration={
                    "target_format": profile.target_format.id,
                    "profile_version": profile.version,
                },
                action=lambda _dependencies: _render_document(
                    content,
                    profile,
                    renderer,
                    project_root,
                    publication_metadata,
                ),
            ),
        ),
        inputs=(input_artifact,),
        targets=(node_key,),
    )
    payload = execution.artifact(node_key).payload
    if not isinstance(payload, dict):
        raise PresentationError(
            "[QG-PRESENTATION-TARGET] cached Target Document is invalid"
        )
    try:
        lowered = _lowered_content(payload.get("lowered"))
        target = _target_document(payload.get("target"))
    except ValueError as exc:
        raise PresentationError(
            f"[QG-PRESENTATION-TARGET] cached Target Document is invalid: {exc}"
        ) from exc
    validate_target_document(profile, target, lowered, publication_metadata)
    return lowered, target, execution


def _render_document(
    content: Content,
    profile: PresentationProfile,
    renderer: Renderer,
    project_root: Path,
    publication_metadata: tuple[tuple[str, str], ...],
) -> dict[str, Any]:
    lowered = lower_content(content, profile)
    try:
        target = renderer.render(
            RenderRequest(
                content,
                profile,
                project_root,
                lowered,
                publication_metadata,
            )
        )
    except PresentationError:
        raise
    except Exception as exc:
        raise PresentationError(
            f"[QG-PRESENTATION-RENDER] Profile {profile.id!r} failed: {exc}"
        ) from exc
    validate_target_document(profile, target, lowered, publication_metadata)
    return {
        "lowered": {
            "target_format": lowered.target_format,
            "content_fingerprint": lowered.content_fingerprint,
            "blocks": [
                {
                    "id": block.id,
                    "kind": block.kind,
                    "role": block.role,
                    "style_selector": block.style_selector,
                    "semantic_style": block.semantic_style,
                    "physical_style": block.physical_style,
                    "physical_properties": block.physical_properties,
                    "parent_id": block.parent_id,
                    "order": block.order,
                }
                for block in lowered.blocks
            ],
            "layout": lowered.layout,
            "fingerprint": lowered.fingerprint,
        },
        "target": {
            "target_format": target.target_format,
            "syntax": target.syntax,
            "payload": base64.b64encode(target.payload).decode("ascii"),
            "fingerprint": target.fingerprint,
            "lowering_fingerprint": target.lowering_fingerprint,
            "publication_metadata": target.publication_metadata,
        },
    }


def _lowered_content(raw: Any) -> LoweredContent:
    document = _object(raw, "Lowered Content")
    raw_blocks = document.get("blocks")
    if not isinstance(raw_blocks, list):
        raise ValueError("Lowered Content blocks must be a list")
    if any(not isinstance(item, dict) for item in raw_blocks):
        raise ValueError("Lowered Content block is invalid")
    return LoweredContent(
        target_format=_text(document, "target_format"),
        content_fingerprint=_fingerprint(document, "content_fingerprint"),
        blocks=tuple(
            LoweredBlock(
                id=_text(block, "id"),
                kind=_text(block, "kind"),
                role=_optional_text(block.get("role")),
                style_selector=_text(block, "style_selector"),
                semantic_style=_text(block, "semantic_style"),
                physical_style=_optional_text(block.get("physical_style")),
                physical_properties=(
                    dict(block.get("physical_properties", {}))
                    if isinstance(block.get("physical_properties", {}), dict)
                    else {}
                ),
                parent_id=_optional_text(block.get("parent_id")),
                order=int(block.get("order", 0)),
            )
            for item in raw_blocks
            for block in (dict(item),)
        ),
        layout=(
            dict(document.get("layout", {}))
            if isinstance(document.get("layout", {}), dict)
            else {}
        ),
        fingerprint=_fingerprint(document, "fingerprint"),
    )


def _target_document(raw: Any) -> TargetDocument:
    document = _object(raw, "Target Document")
    encoded = _text(document, "payload")
    try:
        payload = base64.b64decode(encoded, validate=True)
    except ValueError as exc:
        raise ValueError("Target Document payload is not valid base64") from exc
    metadata = document.get("publication_metadata", ())
    if not isinstance(metadata, (list, tuple)):
        raise ValueError("Target Document metadata must be a sequence")
    return TargetDocument(
        target_format=_text(document, "target_format"),
        syntax=_text(document, "syntax"),
        payload=payload,
        fingerprint=_fingerprint(document, "fingerprint"),
        lowering_fingerprint=_optional_text(document.get("lowering_fingerprint")),
        publication_metadata=tuple(
            (str(item[0]), str(item[1]))
            for item in metadata
            if isinstance(item, (list, tuple)) and len(item) == 2
        ),
    )


def _renderer_fingerprint(renderer: Renderer) -> str:
    implementation = type(renderer)
    try:
        source = inspect.getsource(implementation)
    except (OSError, TypeError):
        source = repr(implementation)
    return fingerprint_value(
        {
            "module": implementation.__module__,
            "name": implementation.__qualname__,
            "source": source,
        }
    )


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be an object")
    return dict(value)


def _text(document: dict[str, Any], key: str) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be non-empty text")
    return value


def _optional_text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _fingerprint(document: dict[str, Any], key: str) -> str:
    value = _text(document, key)
    digest = value.removeprefix("sha256:")
    if len(digest) != 64 or any(
        character not in "0123456789abcdef" for character in digest
    ):
        raise ValueError(f"{key} must use sha256")
    return value
