"""Target-aware Presentation contracts and renderer discovery."""

from __future__ import annotations

import importlib
import tempfile
from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any, Protocol

from atomdocs.content import Block, Content
from atomdocs.contracts import ChannelSpec, PresentationSpec
from atomdocs.errors import PluginError, PresentationError
from atomdocs.fingerprints import fingerprint_bytes, fingerprint_value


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
    layout: dict[str, Any]
    options: dict[str, Any]

    def resolve_semantic_style(self, block: Block) -> tuple[SemanticStyle, str]:
        bindings = {item.selector: item.semantic_style for item in self.style_bindings}
        candidates: tuple[tuple[str, ...], ...] = (
            (f"block:{block.id}",),
            (f"role:{block.role}",) if block.role is not None else (),
            tuple(f"slot:{slot}" for slot in block.binding_ids),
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
                return self.semantic_style(style_id), next(
                    item for item in group if bindings.get(item) == style_id
                )
        if block.kind == "heading":
            style_id = f"heading-{block.depth}"
            return self.semantic_style(style_id), f"default:depth:{block.depth}"
        defaults = {
            "paragraph": "body",
            "code": "code",
            "unordered_list": "unordered-list",
            "ordered_list": "ordered-list",
            "table": "table",
            "media": "media",
        }
        try:
            style_id = defaults[block.kind]
            return self.semantic_style(style_id), f"default:kind:{block.kind}"
        except KeyError as exc:
            raise PresentationError(
                f"Block {block.id!r} has no default Semantic Style"
            ) from exc

    def semantic_style_for(self, block: Block) -> SemanticStyle:
        return self.resolve_semantic_style(block)[0]

    def semantic_style(self, style_id: str) -> SemanticStyle:
        try:
            return next(item for item in self.semantic_styles if item.id == style_id)
        except StopIteration:
            return SemanticStyle(style_id, {}, frozenset())

    def physical_style_for(self, semantic_style: str) -> str | None:
        physical = self.physical_style(semantic_style)
        return physical.native_id if physical is not None else None

    def physical_style(self, semantic_style: str) -> PhysicalStyle | None:
        try:
            return next(
                item
                for item in self.physical_styles
                if item.semantic_style == semantic_style
            )
        except StopIteration:
            return None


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


def lower_content(
    content: Content,
    profile: PresentationProfile,
) -> LoweredContent:
    blocks = []
    for block in content.blocks:
        semantic, selector = profile.resolve_semantic_style(block)
        physical = profile.physical_style(semantic.id)
        blocks.append(
            LoweredBlock(
                id=block.id,
                kind=block.kind,
                role=block.role,
                style_selector=selector,
                semantic_style=semantic.id,
                physical_style=physical.native_id if physical is not None else None,
                physical_properties=(
                    dict(physical.properties) if physical is not None else {}
                ),
                parent_id=block.parent_id,
                order=block.order,
            )
        )
    selected = tuple(blocks)
    value = {
        "target_format": profile.target_format.id,
        "content": content.fingerprint,
        "blocks": [
            {
                "id": block.id,
                "kind": block.kind,
                "role": block.role,
                "style_selector": block.style_selector,
                "semantic_style": block.semantic_style,
                "physical_style": block.physical_style,
                "physical_properties": block.physical_properties,
                "parent": block.parent_id,
                "order": block.order,
            }
            for block in selected
        ],
        "layout": dict(profile.layout),
    }
    return LoweredContent(
        target_format=profile.target_format.id,
        content_fingerprint=content.fingerprint,
        blocks=selected,
        layout=profile.layout,
        fingerprint=fingerprint_value(value),
    )


@dataclass(frozen=True, slots=True)
class RenderRequest:
    content: Content
    profile: PresentationProfile
    project_root: Path
    lowered: LoweredContent | None = None
    publication_metadata: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.lowered is None:
            object.__setattr__(
                self,
                "lowered",
                lower_content(self.content, self.profile),
            )


@dataclass(frozen=True, slots=True)
class TargetDocument:
    target_format: str
    syntax: str
    payload: bytes
    fingerprint: str
    lowering_fingerprint: str | None = None
    publication_metadata: tuple[tuple[str, str], ...] = ()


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


def load_profile(
    profile_id: str,
    spec: PresentationSpec,
    project_root: Path,
) -> PresentationProfile:
    target_format = TARGET_FORMATS.get(spec.target_format)
    if target_format is None:
        raise PresentationError(
            f"[QG-PRESENTATION-PROFILE] unknown Target Format {spec.target_format!r}"
        )
    output = _local_output(project_root, spec.output)
    if output.suffix.lower() != target_format.extension:
        raise PresentationError(
            f"[QG-PRESENTATION-PROFILE] output for {target_format.id!r} must end "
            f"with {target_format.extension}"
        )
    template = _local_file(project_root, spec.template) if spec.template else None
    template_fingerprint = (
        fingerprint_bytes(template.read_bytes()) if template is not None else None
    )
    bindings = tuple(
        StyleBinding(selector, semantic)
        for selector, semantic in spec.style_bindings.items()
    )
    semantic_ids = {
        *spec.semantic_styles,
        *spec.physical_styles,
        *spec.style_bindings.values(),
    }
    semantic_styles = tuple(
        SemanticStyle(
            semantic,
            _freeze_dict(
                spec.semantic_styles[semantic].intents
                if semantic in spec.semantic_styles
                else {}
            ),
            frozenset(
                spec.semantic_styles[semantic].required_capabilities
                if semantic in spec.semantic_styles
                else ()
            ),
        )
        for semantic in sorted(semantic_ids)
    )
    physical = tuple(
        PhysicalStyle(
            semantic,
            target_format.id,
            physical.native_id,
            _freeze_dict(physical.properties),
        )
        for semantic, physical in spec.physical_styles.items()
    )
    bound_semantics = {item.semantic_style for item in bindings}
    physical_semantics = {item.semantic_style for item in physical}
    missing = bound_semantics - physical_semantics
    if missing:
        raise PresentationError(
            "[QG-PRESENTATION-STYLE] bound Semantic Styles have no Physical Style: "
            f"{sorted(missing)}"
        )
    profile_value = spec.model_dump(mode="json")
    profile_value["id"] = profile_id
    return PresentationProfile(
        id=profile_id,
        version=spec.version,
        fingerprint=fingerprint_value(profile_value),
        target_format=target_format,
        renderer=spec.renderer or target_format.id,
        output=output,
        template=template,
        template_fingerprint=template_fingerprint,
        semantic_styles=semantic_styles,
        style_bindings=bindings,
        physical_styles=physical,
        layout=_freeze_dict(spec.layout),
        options=_freeze_dict(spec.options),
    )


def load_channels(
    specs: dict[str, ChannelSpec],
) -> dict[str, TargetChannel]:
    return {
        channel_id: TargetChannel(
            id=channel_id,
            version=spec.version,
            presentation_ids=spec.presentations,
            default_presentation_id=spec.default or spec.presentations[0],
            constraints=_freeze_dict(spec.constraints),
            fingerprint=fingerprint_value(
                {"id": channel_id, **spec.model_dump(mode="json")}
            ),
        )
        for channel_id, spec in specs.items()
    }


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
                f"got {len(matches)}"
            )
        candidate = matches[0].load()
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
    targets = {
        "block": {block.id for block in content.blocks},
        "role": {block.role for block in content.blocks if block.role is not None},
        "slot": {binding.slot_id for binding in content.slot_bindings},
        "kind": {block.kind for block in content.blocks},
    }
    for binding in profile.style_bindings:
        selector_kind, separator, target = binding.selector.partition(":")
        if (
            not separator
            or selector_kind not in targets
            or target not in targets[selector_kind]
        ):
            raise PresentationError(
                "[QG-PRESENTATION-STYLE] Style Binding selector does not match "
                f"Content: {binding.selector!r}"
            )
    for block in content.blocks:
        profile.semantic_style_for(block)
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


def _local_output(root: Path, value: Path) -> Path:
    path = (root / value).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise PresentationError(
            f"[QG-PRESENTATION-PROFILE] Artifact output escapes project: {value}"
        ) from exc
    return path


def _local_file(root: Path, value: Path) -> Path:
    path = (root / value).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise PresentationError(
            f"[QG-PRESENTATION-PROFILE] Presentation Template escapes project: {value}"
        ) from exc
    if not path.is_file():
        raise PresentationError(
            f"[QG-PRESENTATION-PROFILE] Presentation Template not found: {path}"
        )
    return path


def _freeze_dict(value: dict[str, Any]) -> dict[str, Any]:
    def freeze(item: Any) -> Any:
        if isinstance(item, dict):
            return {key: freeze(child) for key, child in item.items()}
        if isinstance(item, (list, tuple)):
            return tuple(freeze(child) for child in item)
        return item

    return {key: freeze(item) for key, item in value.items()}
