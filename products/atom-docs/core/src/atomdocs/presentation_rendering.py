"""Discover renderers, validate target documents, and publish artifacts."""

from __future__ import annotations

import importlib
import tempfile
from importlib.metadata import entry_points
from pathlib import Path

from atomdocs.content import Content
from atomdocs.errors import PluginError, PresentationError
from atomdocs.fingerprints import fingerprint_bytes
from atomdocs.presentation_models import (
    Artifact,
    LoweredContent,
    PresentationProfile,
    Renderer,
    TargetDocument,
)
from atomdocs.presentation_lowering import RenderRequest, lower_content

def target_document(
    target_format: str,
    syntax: str,
    payload: bytes,
    lowering_fingerprint: str | None = None,
    publication_metadata: tuple[tuple[str, str], ...] = (),
) -> TargetDocument:
    return TargetDocument(
        target_format=target_format,
        syntax=syntax,
        payload=payload,
        fingerprint=fingerprint_bytes(payload),
        lowering_fingerprint=lowering_fingerprint,
        publication_metadata=publication_metadata,
    )

def load_renderer(reference: str) -> Renderer:
    if ":" in reference:
        module_ref, attribute = reference.rsplit(":", 1)
        try:
            candidate = getattr(importlib.import_module(module_ref), attribute)
        except (ImportError, AttributeError) as exc:
            raise PluginError(f"cannot import renderer {reference!r}: {exc}") from exc
    else:
        matches = [
            item
            for item in entry_points(group="atomdocs.renderers")
            if item.name == reference
        ]
        if len(matches) != 1:
            raise PluginError(
                f"expected one atomdocs.renderers entry point named {reference!r}, "
                f"got {len(matches)}",
                subject=reference,
                details={
                    "entry_point_group": "atomdocs.renderers",
                    "provider_count": len(matches),
                    "providers": sorted(getattr(ep, "value", "unknown") for ep in matches),
                },
            )
        try:
            candidate = matches[0].load()
        except (ImportError, AttributeError) as exc:
            raise PluginError(f"cannot import renderer {reference!r}: {exc}") from exc
    renderer = candidate() if isinstance(candidate, type) else candidate
    required = ("render", "name", "version", "target_formats", "capabilities")
    missing = [attribute for attribute in required if not hasattr(renderer, attribute)]
    if missing:
        raise PluginError(
            f"renderer {reference!r} is missing contract attributes: {missing}"
        )
    return renderer


def validate_renderer(
    content: Content,
    profile: PresentationProfile,
    renderer: Renderer,
) -> None:
    selector_kinds = {"block", "role", "slot", "kind", "depth"}
    for binding in profile.style_bindings:
        selector_kind, separator, target = binding.selector.partition(":")
        if (
            not separator
            or selector_kind not in selector_kinds
            or not target
        ):
            raise PresentationError(
                "[QG-PRESENTATION-STYLE] invalid Style Binding selector: "
                f"{binding.selector!r}"
            )
    for block in content.blocks:
        semantic = profile.semantic_style_for(block)
        profile.physical_style(semantic.id)
    if profile.target_format.id not in renderer.target_formats:
        raise PresentationError(
            f"[QG-PRESENTATION-CAPABILITY] Renderer {renderer.name!r} does not "
            f"support Target Format {profile.target_format.id!r}"
        )
    required = _content_capabilities(content)
    required.update(
        capability
        for style in profile.semantic_styles
        for capability in style.required_capabilities
    )
    missing_format = required - profile.target_format.capabilities
    missing_renderer = required - renderer.capabilities
    if missing_format or missing_renderer:
        raise PresentationError(
            "[QG-PRESENTATION-CAPABILITY] missing capabilities: "
            f"format={sorted(missing_format)}, renderer={sorted(missing_renderer)}"
        )


def validate_target_document(
    profile: PresentationProfile,
    document: TargetDocument,
    lowered: LoweredContent,
    publication_metadata: tuple[tuple[str, str], ...] = (),
) -> None:
    if document.target_format != profile.target_format.id:
        raise PresentationError(
            "[QG-PRESENTATION-TARGET] Target Document format does not match Profile"
        )
    if not document.syntax.strip() or not document.payload:
        raise PresentationError(
            "[QG-PRESENTATION-TARGET] Target Document syntax and payload are required"
        )
    if fingerprint_bytes(document.payload) != document.fingerprint:
        raise PresentationError(
            "[QG-PRESENTATION-TARGET] Target Document fingerprint is invalid"
        )
    if document.lowering_fingerprint != lowered.fingerprint:
        raise PresentationError(
            "[QG-PRESENTATION-LOWERING] Target Document does not preserve "
            "the selected Lowering fingerprint"
        )
    if document.publication_metadata != publication_metadata:
        raise PresentationError(
            "[QG-PRESENTATION-METADATA] Target Document does not preserve "
            "the selected Publication Metadata"
        )


def render_target_document(
    content: Content,
    profile: PresentationProfile,
    renderer: Renderer,
    project_root: Path,
    publication_metadata: tuple[tuple[str, str], ...] = (),
) -> tuple[LoweredContent, TargetDocument]:
    """Render immutable Content without writing an Artifact or creating platform state."""

    validate_renderer(content, profile, renderer)
    lowered = lower_content(content, profile)
    try:
        document = renderer.render(
            RenderRequest(
                content=content,
                profile=profile,
                project_root=project_root,
                lowered=lowered,
                publication_metadata=publication_metadata,
            )
        )
    except PresentationError:
        raise
    except Exception as exc:
        raise PresentationError(
            f"[QG-PRESENTATION-RENDER] Profile {profile.id!r} failed: {exc}"
        ) from exc
    validate_target_document(profile, document, lowered, publication_metadata)
    return lowered, document


def write_artifact(
    content: Content,
    profile: PresentationProfile,
    renderer: Renderer,
    document: TargetDocument,
    lowered: LoweredContent,
) -> Artifact:
    profile.output.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=profile.output.parent,
            prefix=f".{profile.output.name}.",
            delete=False,
        ) as stream:
            stream.write(document.payload)
            temporary = Path(stream.name)
        temporary.replace(profile.output)
    except OSError as exc:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise PresentationError(
            f"[QG-PRESENTATION-WRITE] cannot write Artifact {profile.output}: {exc}"
        ) from exc
    return Artifact(
        profile_id=profile.id,
        target_format=profile.target_format.id,
        path=profile.output,
        fingerprint=document.fingerprint,
        content_fingerprint=content.fingerprint,
        profile_version=profile.version,
        profile_fingerprint=profile.fingerprint,
        renderer=renderer.name,
        renderer_version=renderer.version,
        presentation_template_fingerprint=profile.template_fingerprint,
        resource_fingerprints=tuple(
            resource.fingerprint for resource in content.resources
        ),
        lowering_fingerprint=lowered.fingerprint,
        publication_metadata=document.publication_metadata,
    )


def _content_capabilities(content: Content) -> set[str]:
    capability_by_kind = {
        "heading": "heading",
        "paragraph": "paragraph",
        "code": "code",
        "unordered_list": "list",
        "ordered_list": "list",
        "table": "table",
        "media": "media",
    }
    return {"document", *(capability_by_kind[block.kind] for block in content.blocks)}
