"""Target formats, styles, lowerings, documents, and artifact value objects."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from atomdocs.content import Block
from atomdocs.errors import PresentationError

if TYPE_CHECKING:
    from atomdocs.presentation_lowering import RenderRequest


@dataclass(frozen=True, slots=True)
class TargetFormat:
    id: str
    mime_type: str
    extension: str
    capabilities: frozenset[str]


TARGET_FORMATS = {
    "markdown": TargetFormat(
        "markdown",
        "text/markdown",
        ".md",
        frozenset(
            {
                "document",
                "heading",
                "paragraph",
                "code",
                "list",
                "table",
                "media",
                "streaming",
            }
        ),
    ),
    "docx": TargetFormat(
        "docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".docx",
        frozenset(
            {
                "document",
                "heading",
                "paragraph",
                "code",
                "list",
                "table",
                "media",
                "reference-template",
                "native-style",
            }
        ),
    ),
}


@dataclass(frozen=True, slots=True)
class TargetChannel:
    id: str
    version: str
    presentation_ids: tuple[str, ...]
    default_presentation_id: str
    constraints: dict[str, Any]
    fingerprint: str


@dataclass(frozen=True, slots=True)
class SemanticStyle:
    id: str
    element_types: frozenset[str]
    intents: dict[str, Any]
    required_capabilities: frozenset[str]


@dataclass(frozen=True, slots=True)
class PhysicalStyle:
    semantic_style: str
    target_format: str
    native_id: str
    properties: dict[str, Any]


@dataclass(frozen=True, slots=True)
class StyleBinding:
    selector: str
    semantic_style: str


@dataclass(frozen=True, slots=True)
class NativeElementBinding:
    """Stable address of one element in a normalized native template."""

    id: str
    kind: str
    target: str
    registered_style: str


@dataclass(frozen=True, slots=True)
class PresentationProfile:
    id: str
    version: str
    fingerprint: str
    target_format: TargetFormat
    renderer: str
    output: Path
    template: Path | None
    template_fingerprint: str | None
    semantic_styles: tuple[SemanticStyle, ...]
    style_bindings: tuple[StyleBinding, ...]
    physical_styles: tuple[PhysicalStyle, ...]
    style_source: Path
    style_fingerprint: str
    binding_source: Path
    binding_fingerprint: str
    normalized_style_source: Path | None
    normalized_style_fingerprint: str | None
    native_binding_source: Path | None
    native_binding_fingerprint: str | None
    native_bindings: tuple[NativeElementBinding, ...]
    layout: dict[str, Any]
    options: dict[str, Any]

    def native_binding(self, binding_id: str) -> NativeElementBinding:
        try:
            return next(item for item in self.native_bindings if item.id == binding_id)
        except StopIteration as exc:
            raise PresentationError(
                f"unknown native element binding {binding_id!r}"
            ) from exc

    def resolve_semantic_style(self, block: Block) -> tuple[SemanticStyle, str]:
        bindings = {item.selector: item.semantic_style for item in self.style_bindings}
        candidates: tuple[tuple[str, ...], ...] = (
            (f"block:{block.id}",),
            (f"role:{block.role}",) if block.role is not None else (),
            tuple(f"slot:{slot}" for slot in block.binding_ids),
            (f"depth:{block.depth}",) if block.kind == "heading" else (),
            (f"kind:{block.kind}",),
        )
        for group in candidates:
            selected = {bindings[item] for item in group if item in bindings}
            if len(selected) > 1:
                raise PresentationError(
                    f"conflicting semantic Style Bindings for Block {block.id!r}"
                )
            if selected:
                style_id = selected.pop()
                style = self.semantic_style(style_id)
                if block.kind not in style.element_types:
                    raise PresentationError(
                        f"registered Style {style_id!r} does not accept "
                        f"Block kind {block.kind!r}"
                    )
                return style, next(
                    item for item in group if bindings.get(item) == style_id
                )
        raise PresentationError(
            f"Block {block.id!r} has no registered Style Binding"
        )

    def semantic_style_for(self, block: Block) -> SemanticStyle:
        return self.resolve_semantic_style(block)[0]

    def semantic_style(self, style_id: str) -> SemanticStyle:
        try:
            return next(item for item in self.semantic_styles if item.id == style_id)
        except StopIteration as exc:
            raise PresentationError(
                f"unknown registered Style {style_id!r}"
            ) from exc

    def physical_style_for(self, semantic_style: str) -> str:
        return self.physical_style(semantic_style).native_id

    def physical_style(self, semantic_style: str) -> PhysicalStyle:
        try:
            return next(
                item
                for item in self.physical_styles
                if item.semantic_style == semantic_style
            )
        except StopIteration as exc:
            raise PresentationError(
                f"registered Style {semantic_style!r} has no Physical Style"
            ) from exc


@dataclass(frozen=True, slots=True)
class LoweredBlock:
    id: str
    kind: str
    role: str | None
    style_selector: str
    semantic_style: str
    physical_style: str | None
    physical_properties: dict[str, Any]
    parent_id: str | None
    order: int


@dataclass(frozen=True, slots=True)
class LoweredContent:
    target_format: str
    content_fingerprint: str
    blocks: tuple[LoweredBlock, ...]
    layout: dict[str, Any]
    fingerprint: str

    def block(self, block_id: str) -> LoweredBlock:
        try:
            return next(block for block in self.blocks if block.id == block_id)
        except StopIteration as exc:
            raise KeyError(block_id) from exc


@dataclass(frozen=True, slots=True)
class TargetDocument:
    target_format: str
    syntax: str
    payload: bytes
    fingerprint: str
    lowering_fingerprint: str | None = None
    publication_metadata: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class Artifact:
    profile_id: str
    target_format: str
    path: Path
    fingerprint: str
    content_fingerprint: str
    profile_version: str
    profile_fingerprint: str
    renderer: str
    renderer_version: str
    presentation_template_fingerprint: str | None
    resource_fingerprints: tuple[str, ...]
    lowering_fingerprint: str
    publication_metadata: tuple[tuple[str, str], ...]

    def __str__(self) -> str:
        return str(self.path)


class Renderer(Protocol):
    name: str
    version: str
    target_formats: frozenset[str]
    capabilities: frozenset[str]

    def render(self, request: RenderRequest) -> TargetDocument: ...
