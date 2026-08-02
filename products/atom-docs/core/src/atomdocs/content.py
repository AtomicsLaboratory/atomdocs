"""Compile a Template definition graph into immutable Content."""

from __future__ import annotations

import mimetypes
import re
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Generic, Literal, TypeVar

import yaml

from atomdocs.contracts import ContentSpec, GeneratorSpec, SlotValueKind
from atomdocs.data import Object
from atomdocs.errors import ContentError, DiagnosticRange
from atomdocs.fingerprints import fingerprint_bytes, fingerprint_text, fingerprint_value
from atomdocs.generation import (
    ContentGenerator,
    GenerationDeclaration,
    GenerationInput,
    GenerationResult,
    GenerationScope,
    execute_generation,
)


ContentBlockKind = Literal[
    "document",
    "heading",
    "paragraph",
    "code",
    "unordered_list",
    "ordered_list",
    "table",
    "media",
]
DefinitionBlockKind = Literal[
    "document",
    "heading",
    "paragraph",
    "code",
    "unordered_list",
    "ordered_list",
    "table",
    "media",
    "transclusion",
]
RealizationMode = Literal["fixed", "parametric", "generated", "transcluded"]
ReferenceKind = Literal["wiki", "reverse-wiki"]
ReferenceTargetKind = Literal[
    "document",
    "domain",
    "class",
    "field",
    "object",
    "property",
    "projection",
]

HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
UNORDERED = re.compile(r"^\s*[-*+]\s+(.+?)\s*$")
ORDERED = re.compile(r"^\s*\d+[.)]\s+(.+?)\s*$")
TABLE_DIVIDER_CELL = re.compile(r"^:?-{3,}:?$")
MEDIA = re.compile(r"^!\[(?P<alt>.*?)\]\((?P<resource>.+?)\)\s*$")
BLOCK_TRANSCLUSION = re.compile(
    r"^\s*!\[\[(?P<target>(?:block|material):.+)\]\]\s*$"
)
SOURCE_LOCATOR_ANNOTATION = re.compile(
    r"^\s*<!--\s*atomdocs-source:\s*(?P<locator>[^>]+?)\s*-->\s*$",
    re.MULTILINE,
)
CODE_FENCE = re.compile(r"^\s*```(?P<language>[A-Za-z0-9_.+-]*)\s*$")
BLOCK_ANNOTATION = re.compile(
    r"^\s*<!--\s*atomdocs:\s*id=(?P<id>[A-Za-z0-9_.-]+)"
    r"(?:\s+role=(?P<role>[A-Za-z0-9_.-]+))?"
    r"\s*-->\s*$"
)


@dataclass(frozen=True, slots=True)
class Slot:
    id: str
    provider_kind: Literal["object", "diagnostic-instances"] = "object"
    required: bool = True
    value_kind: SlotValueKind = "object"
    class_id: str | None = None

    @property
    def model_id(self) -> str | None:
        return self.class_id


@dataclass(frozen=True, slots=True)
class SlotBinding:
    slot_id: str
    provider_kind: Literal["object", "diagnostic-instances"]
    provider_id: str
    provider_fingerprint: str
    value_kind: SlotValueKind = "object"
    property_id: str | None = None

    @property
    def field_id(self) -> str | None:
        """Compatibility projection of the bound Property's Field ID."""

        if self.property_id is None:
            return None
        _, separator, field_id = self.property_id.rpartition("#")
        return field_id if separator else self.property_id


@dataclass(frozen=True, slots=True)
class ContextProvider:
    id: str
    kind: Literal["diagnostic-instances"]
    value: Any
    fingerprint: str
    value_kind: SlotValueKind = "diagnostic_set"


@dataclass(frozen=True, slots=True)
class Resource:
    id: str
    media_type: str
    path: Path
    fingerprint: str
    source: str


@dataclass(frozen=True, slots=True)
class BlockTarget:
    """A stable Project-local address for one Block in another Draft."""

    draft_id: str
    block_id: str

    @classmethod
    def parse(cls, value: str) -> "BlockTarget":
        selected = value.strip()
        if not selected.startswith("block:"):
            raise ContentError(
                "[QG-CONTENT-TRANSCLUSION] Block target must start with 'block:'"
            )
        draft_id, separator, block_id = selected.removeprefix("block:").rpartition("#")
        identity = r"[A-Za-z0-9][A-Za-z0-9._-]*"
        if (
            not separator
            or not re.fullmatch(identity, draft_id.strip())
            or not re.fullmatch(identity, block_id.strip())
        ):
            raise ContentError(
                "[QG-CONTENT-TRANSCLUSION] Block target must use "
                "'block:<draft-id>#<block-id>'"
            )
        return cls(draft_id.strip(), block_id.strip())

    @property
    def canonical(self) -> str:
        return f"block:{self.draft_id}#{self.block_id}"


@dataclass(frozen=True, slots=True)
class MaterialTextSpan:
    """A zero-based, end-exclusive text slice inside one Material Fragment."""

    start: int
    end: int

    def __post_init__(self) -> None:
        if self.start < 0 or self.end <= self.start:
            raise ContentError(
                "[QG-CONTENT-SOURCE-REFERENCE] Text Span must use "
                "non-negative, increasing offsets"
            )

    @property
    def canonical(self) -> str:
        return f"text[{self.start}:{self.end}]"


@dataclass(frozen=True, slots=True)
class MaterialTableCell:
    """A zero-based row and column projection inside one table Fragment."""

    row: int
    column: int

    def __post_init__(self) -> None:
        if self.row < 0 or self.column < 0:
            raise ContentError(
                "[QG-CONTENT-SOURCE-REFERENCE] Table Cell must use "
                "non-negative row and column indices"
            )

    @property
    def canonical(self) -> str:
        return f"cell[{self.row},{self.column}]"


MaterialProjection = MaterialTextSpan | MaterialTableCell


@dataclass(frozen=True, slots=True)
class MaterialTarget:
    """A stable address for one Fragment in one governed Material."""

    material_id: str
    fragment_id: str
    projection: MaterialProjection | None = None

    @classmethod
    def parse(cls, value: str) -> "MaterialTarget":
        selected = value.strip()
        if not selected.startswith("material:"):
            raise ContentError(
                "[QG-CONTENT-SOURCE-REFERENCE] Material target must start "
                "with 'material:'"
            )
        material_id, separator, fragment_and_projection = selected.removeprefix(
            "material:"
        ).partition("#")
        fragment_id, projection_separator, projection_source = (
            fragment_and_projection.partition("::")
        )
        identity = r"[A-Za-z0-9][A-Za-z0-9._-]*"
        fragment = r"[A-Za-z0-9][A-Za-z0-9._:/-]*"
        if (
            not separator
            or not re.fullmatch(identity, material_id.strip())
            or not re.fullmatch(fragment, fragment_id.strip())
        ):
            raise ContentError(
                "[QG-CONTENT-SOURCE-REFERENCE] Material target must use "
                "'material:<material-id>#<fragment-id>'"
            )
        projection: MaterialProjection | None = None
        if projection_separator:
            text_span = re.fullmatch(r"text\[(\d+):(\d+)\]", projection_source)
            table_cell = re.fullmatch(r"cell\[(\d+),(\d+)\]", projection_source)
            if text_span:
                projection = MaterialTextSpan(
                    int(text_span.group(1)),
                    int(text_span.group(2)),
                )
            elif table_cell:
                projection = MaterialTableCell(
                    int(table_cell.group(1)),
                    int(table_cell.group(2)),
                )
            else:
                raise ContentError(
                    "[QG-CONTENT-SOURCE-REFERENCE] Material projection must use "
                    "'::text[<start>:<end>]' or '::cell[<row>,<column>]'"
                )
        return cls(material_id.strip(), fragment_id.strip(), projection)

    @property
    def canonical(self) -> str:
        base = f"material:{self.material_id}#{self.fragment_id}"
        return f"{base}::{self.projection.canonical}" if self.projection else base

    @property
    def fragment(self) -> "MaterialTarget":
        """Return the canonical whole-Fragment target for a projected target."""

        return MaterialTarget(self.material_id, self.fragment_id)


TransclusionTarget = BlockTarget | MaterialTarget


def parse_transclusion_target(value: str) -> TransclusionTarget:
    selected = value.strip()
    if selected.startswith("block:"):
        return BlockTarget.parse(selected)
    if selected.startswith("material:"):
        return MaterialTarget.parse(selected)
    raise ContentError(
        "[QG-CONTENT-TRANSCLUSION] target must start with 'block:' or 'material:'"
    )


@dataclass(frozen=True, slots=True)
class BlockOrigin:
    """Immediate transclusion origin retained by the consuming Content."""

    draft_id: str
    block_id: str
    content_fingerprint: str


@dataclass(frozen=True, slots=True)
class MaterialOrigin:
    """Source lineage retained by one transcluded Material Fragment."""

    material_id: str
    fragment_id: str
    source_locator: str
    source_fingerprint: str
    content_fingerprint: str
    fingerprint: str
    projection: str | None = None


def origin_value(
    origin: BlockOrigin | MaterialOrigin | None,
) -> dict[str, Any] | None:
    if isinstance(origin, BlockOrigin):
        return {
            "kind": "block",
            "draft_id": origin.draft_id,
            "block_id": origin.block_id,
            "content_fingerprint": origin.content_fingerprint,
        }
    if isinstance(origin, MaterialOrigin):
        value = {
            "kind": "material",
            "material_id": origin.material_id,
            "fragment_id": origin.fragment_id,
            "source_locator": origin.source_locator,
            "source_fingerprint": origin.source_fingerprint,
            "content_fingerprint": origin.content_fingerprint,
            "fingerprint": origin.fingerprint,
        }
        if origin.projection is not None:
            value["projection"] = origin.projection
        return value
    return None


@dataclass(frozen=True, slots=True)
class TransclusionValue:
    """One already-realized Block and its optional local Resource."""

    target: TransclusionTarget
    block: "Block"
    content_fingerprint: str
    resource: Resource | None = None
    origin: BlockOrigin | MaterialOrigin | None = None


@dataclass(frozen=True, slots=True)
class Reference:
    """A visible piece of Block text and the semantic object it points to."""

    text: str
    target: str
    kind: ReferenceKind
    path: str
    start: int
    end: int
    target_kind: ReferenceTargetKind | None = None
    target_id: str | None = None
    target_fingerprint: str | None = None
    lineage: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class ReferenceResolution:
    """Resolved semantic target and the value used for visible projection."""

    value: Any
    kind: ReferenceTargetKind
    id: str
    fingerprint: str
    lineage: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class InlineText:
    """Visible text and occurrence-level semantic references parsed from source."""

    text: str
    references: tuple[Reference, ...] = ()


def parse_inline_references(
    source: str,
    *,
    path: str = "text",
    resolve: Callable[[str], Any] | None = None,
) -> InlineText:
    """Parse Wiki Links and Reverse Wiki Links into occurrence-level references.

    Wiki Link:
        [[target]]
        [[target|label]]

    Reverse Wiki Link:
        [[authored text -> target]]
    """

    visible: list[str] = []
    references: list[Reference] = []
    source_offset = 0
    visible_offset = 0

    def fail(code: str, message: str, start: int, end: int) -> None:
        raise ContentError(
            f"[{code}] {message}",
            path=path,
            resource_kind="text",
            range=DiagnosticRange.from_offsets(source, start, end),
            phase="parse-reference",
        )

    while source_offset < len(source):
        opening = source.find("[[", source_offset)
        closing_before_opening = source.find("]]", source_offset)
        if closing_before_opening >= 0 and (
            opening < 0 or closing_before_opening < opening
        ):
            fail(
                "QG-CONTENT-REFERENCE",
                "closing ]] has no matching [[",
                closing_before_opening,
                closing_before_opening + 2,
            )
        if opening < 0:
            remainder = source[source_offset:]
            visible.append(remainder)
            visible_offset += len(remainder)
            break
        prefix = source[source_offset:opening]
        if opening > 0 and source[opening - 1] == "!":
            fail(
                "QG-CONTENT-TRANSCLUSION",
                "Block transclusion must occupy a standalone Block",
                opening - 1,
                opening + 2,
            )
        visible.append(prefix)
        visible_offset += len(prefix)
        closing = source.find("]]", opening + 2)
        if closing < 0:
            fail(
                "QG-CONTENT-REFERENCE",
                "opening [[ has no matching ]]",
                opening,
                len(source),
            )
        body = source[opening + 2 : closing]
        if "[[" in body:
            fail(
                "QG-CONTENT-REFERENCE",
                "inline references cannot be nested",
                opening,
                closing + 2,
            )
        text: str
        target: str
        kind: ReferenceKind
        resolution: ReferenceResolution | Any | None = None
        reverse_delimiter = " -> "
        if reverse_delimiter in body:
            if "|" in body or body.count(reverse_delimiter) != 1:
                fail(
                    "QG-CONTENT-REFERENCE",
                    "ambiguous Reverse Wiki Link",
                    opening,
                    closing + 2,
                )
            text, target = (part.strip() for part in body.split(reverse_delimiter, 1))
            kind = "reverse-wiki"
            if not text:
                fail(
                    "QG-CONTENT-REFERENCE",
                    "Reverse Wiki Link requires display text",
                    opening,
                    closing + 2,
                )
        elif "|" in body:
            if body.count("|") != 1:
                fail(
                    "QG-CONTENT-REFERENCE",
                    "ambiguous Wiki Link",
                    opening,
                    closing + 2,
                )
            target, text = (part.strip() for part in body.split("|", 1))
            kind = "wiki"
            if not text:
                fail(
                    "QG-CONTENT-REFERENCE",
                    "Wiki Link label must not be empty",
                    opening,
                    closing + 2,
                )
        else:
            target = body.strip()
            text = target
            kind = "wiki"
        if not target:
            fail(
                "QG-CONTENT-REFERENCE",
                f"{kind} target must not be empty",
                opening,
                closing + 2,
            )
        if resolve is not None:
            resolution = resolve(target)
        if kind == "wiki" and "|" not in body and resolve is not None:
            selected_value = (
                resolution.value
                if isinstance(resolution, ReferenceResolution)
                else resolution
            )
            text = _reference_display_value(target, selected_value)
        if any(delimiter in text for delimiter in ("{{", "{%", "{#")):
            fail(
                "QG-CONTENT-REFERENCE",
                "display text must be authored text, not unsupported interpolation syntax",
                opening,
                closing + 2,
            )
        start = visible_offset
        visible.append(text)
        visible_offset += len(text)
        references.append(
            Reference(
                text=text,
                target=target,
                kind=kind,
                path=path,
                start=start,
                end=visible_offset,
                target_kind=(
                    resolution.kind
                    if isinstance(resolution, ReferenceResolution)
                    else None
                ),
                target_id=(
                    resolution.id
                    if isinstance(resolution, ReferenceResolution)
                    else None
                ),
                target_fingerprint=(
                    resolution.fingerprint
                    if isinstance(resolution, ReferenceResolution)
                    else None
                ),
                lineage=(
                    resolution.lineage
                    if isinstance(resolution, ReferenceResolution)
                    else ()
                ),
            )
        )
        source_offset = closing + 2
    return InlineText("".join(visible), tuple(references))


def _reference_display_value(target: str, value: Any) -> str:
    if value is None or isinstance(value, (dict, list, tuple, set)):
        raise ContentError(
            "[QG-CONTENT-REFERENCE] Wiki Link "
            f"{target!r} must resolve to a visible scalar value"
        )
    return str(value)


def _context_reference_resolver(
    context: dict[str, Any],
    bindings: dict[str, SlotBinding] | None = None,
    objects: dict[str, Object] | None = None,
    reference_targets: dict[str, ReferenceResolution] | None = None,
) -> Callable[[str], Any]:
    def resolve(target: str) -> Any:
        explicit = (reference_targets or {}).get(target)
        if explicit is not None:
            return explicit
        segments = target.split(".")
        root = segments[0]
        if root not in context:
            # A normal Wiki Link may point to a document identity rather than a
            # structured Content Slot. In that case its canonical target is its
            # visible value.
            return ReferenceResolution(
                value=target,
                kind="document",
                id=target,
                fingerprint=fingerprint_text(target),
            )
        binding = (bindings or {}).get(root)
        object_ = (
            (objects or {}).get(binding.provider_id)
            if binding is not None and binding.provider_kind == "object"
            else None
        )
        if (
            object_ is not None
            and binding is not None
            and binding.property_id is not None
            and len(segments) == 1
        ):
            property_ = object_.property(binding.field_id or "")
            return ReferenceResolution(
                value=context[root],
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
        if object_ is not None and len(segments) == 1:
            return ReferenceResolution(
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
        property_ = (
            object_.property(segments[1])
            if object_ is not None and len(segments) > 1
            else None
        )
        value: Any = context[root]
        for segment in segments[1:]:
            try:
                if isinstance(value, dict):
                    value = value[segment]
                elif isinstance(value, (list, tuple)) and segment.isdecimal():
                    value = value[int(segment)]
                else:
                    value = getattr(value, segment)
            except (AttributeError, IndexError, KeyError, TypeError) as exc:
                raise ContentError(
                    "[QG-CONTENT-REFERENCE] structured target "
                    f"{target!r} cannot be resolved"
                ) from exc
        if property_ is None:
            return value
        lineage = (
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
                    for source_id, fingerprint in property_.source_fingerprints
                ),
            ),
        )
        if len(segments) == 2:
            return ReferenceResolution(
                value=value,
                kind="property",
                id=property_.id,
                fingerprint=property_.fingerprint,
                lineage=lineage,
            )
        return ReferenceResolution(
            value=value,
            kind="projection",
            id=target,
            fingerprint=fingerprint_value(
                {
                    "property": property_.fingerprint,
                    "path": segments[2:],
                    "value": repr(value),
                }
            ),
            lineage=lineage,
        )

    return resolve


def _reference_slot_ids(
    *sources: str,
    declared_slots: set[str] | None = None,
) -> set[str]:
    """Return structured Slot roots named by inline reference targets."""

    slots: set[str] = set()
    for source in sources:
        parsed = parse_inline_references(source)
        for reference in parsed.references:
            root, separator, _ = reference.target.partition(".")
            if (
                re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", root)
                and (separator or root in (declared_slots or set()))
            ):
                slots.add(root)
    return slots


@dataclass(frozen=True, slots=True)
class BlockDefinition:
    id: str
    kind: DefinitionBlockKind
    realization_mode: RealizationMode
    parent_id: str | None
    order: int
    slot_ids: tuple[str, ...] = ()
    role: str | None = None
    text: str = ""
    language: str = ""
    items: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()
    alt_text: str = ""
    resource_ref: str = ""
    generation: GenerationDeclaration | None = None
    transclusion: TransclusionTarget | None = None
    literal: bool = False
    mode_source: Literal["inferred", "explicit"] = "inferred"


@dataclass(frozen=True, slots=True)
class Block:
    id: str
    definition_id: str
    kind: ContentBlockKind
    parent_id: str | None
    order: int
    binding_ids: tuple[str, ...] = ()
    role: str | None = None
    text: str = ""
    language: str = ""
    depth: int = 0
    items: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()
    alt_text: str = ""
    resource_id: str | None = None
    references: tuple[Reference, ...] = ()
    origin: BlockOrigin | MaterialOrigin | None = None

    @property
    def slots(self) -> tuple[str, ...]:
        return self.binding_ids


NodeT = TypeVar("NodeT", BlockDefinition, Block)


@dataclass(frozen=True, slots=True)
class BlockGraph(Generic[NodeT]):
    root_id: str
    nodes: tuple[NodeT, ...]

    def __post_init__(self) -> None:
        identities = [node.id for node in self.nodes]
        if len(set(identities)) != len(identities):
            raise ValueError("Block Graph node ids must be unique")
        if self.root_id not in identities:
            raise ValueError("Block Graph root must exist")
        by_id = {node.id: node for node in self.nodes}
        root = by_id[self.root_id]
        if root.parent_id is not None:
            raise ValueError("Block Graph root must not have a parent")
        for node in self.nodes:
            if node.id != self.root_id and node.parent_id not in by_id:
                raise ValueError(f"Block Graph node {node.id!r} has no parent")
            visited: set[str] = set()
            current = node
            while current.parent_id is not None:
                if current.id in visited:
                    raise ValueError("Block Graph contains a cycle")
                visited.add(current.id)
                current = by_id[current.parent_id]
        orders = [node.order for node in self.nodes]
        if len(set(orders)) != len(orders) or orders != sorted(orders):
            raise ValueError("Block Graph reading order must be unique and increasing")

    def node(self, node_id: str) -> NodeT:
        try:
            return next(node for node in self.nodes if node.id == node_id)
        except StopIteration as exc:
            raise KeyError(node_id) from exc


@dataclass(frozen=True, slots=True)
class Template:
    id: str
    version: str
    slots: tuple[Slot, ...]
    graph: BlockGraph[BlockDefinition]


@dataclass(frozen=True, slots=True)
class OutlineEntry:
    block_id: str
    title: str
    depth: int
    parent_id: str | None
    order: int
    anchor: str


@dataclass(frozen=True, slots=True)
class Content:
    template_id: str
    template_version: str
    slot_bindings: tuple[SlotBinding, ...]
    resources: tuple[Resource, ...]
    generation_results: tuple[GenerationResult, ...]
    graph: BlockGraph[Block]
    fingerprint: str

    @property
    def blocks(self) -> tuple[Block, ...]:
        return tuple(block for block in self.graph.nodes if block.kind != "document")

    def slot(self, slot_id: str) -> SlotBinding:
        try:
            return next(item for item in self.slot_bindings if item.slot_id == slot_id)
        except StopIteration as exc:
            raise KeyError(slot_id) from exc

    def block(self, block_id: str) -> Block:
        return self.graph.node(block_id)

    def resource(self, resource_id: str) -> Resource:
        try:
            return next(item for item in self.resources if item.id == resource_id)
        except StopIteration as exc:
            raise KeyError(resource_id) from exc

    def outline(self) -> tuple[OutlineEntry, ...]:
        headings = {block.id: block for block in self.blocks if block.kind == "heading"}
        return tuple(
            OutlineEntry(
                block_id=block.id,
                title=block.text,
                depth=block.depth,
                parent_id=block.parent_id if block.parent_id in headings else None,
                order=block.order,
                anchor=block.id,
            )
            for block in self.blocks
            if block.kind == "heading"
        )


@dataclass(frozen=True, slots=True)
class _InputBlock:
    id: str
    kind: ExcludeDocumentKind
    role: str | None = None
    text: str = ""
    language: str = ""
    source_level: int = 0
    items: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()
    alt_text: str = ""
    resource_ref: str = ""
    transclusion: TransclusionTarget | None = None


ExcludeDocumentKind = Literal[
    "heading",
    "paragraph",
    "code",
    "unordered_list",
    "ordered_list",
    "table",
    "media",
    "transclusion",
]


def load_material_transclusions(
    spec: ContentSpec,
    project_root: Path,
    source_fingerprints: dict[tuple[str, str], str],
) -> dict[str, TransclusionValue]:
    """Compile governed Material Markdown into stable, read-only Fragments."""

    values: dict[str, TransclusionValue] = {}
    root = project_root.resolve()
    for material_id, material in sorted(spec.materials.items()):
        path = (root / material.content).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ContentError(
                f"[QG-CONTENT-SOURCE-REFERENCE] Material {material_id!r} "
                "content escapes Project"
            ) from exc
        if not path.is_file():
            raise ContentError(
                f"[QG-CONTENT-SOURCE-REFERENCE] Material {material_id!r} "
                f"content not found: {material.content}"
            )
        source_fingerprint = (
            source_fingerprints.get((material.dataset, material.source))
            if material.dataset is not None and material.source is not None
            else fingerprint_bytes(path.read_bytes())
        )
        if source_fingerprint is None:
            raise ContentError(
                f"[QG-CONTENT-SOURCE-REFERENCE] Material {material_id!r} "
                "references an unavailable Source"
            )
        source = path.read_text(encoding="utf-8")
        for locator, fragment_source in _material_fragment_chunks(source):
            inputs = tuple(_parse_input(fragment_source))
            if not inputs:
                continue
            kind_counts: dict[str, int] = {}
            for input_ in inputs:
                kind_counts[input_.kind] = kind_counts.get(input_.kind, 0) + 1
                fragment_id = (
                    locator
                    if len(inputs) == 1
                    else (
                        f"{locator}/{input_.kind}:"
                        f"{kind_counts[input_.kind]}"
                    )
                )
                target = MaterialTarget(material_id, fragment_id)
                if input_.kind == "transclusion":
                    raise ContentError(
                        "[QG-CONTENT-SOURCE-REFERENCE] Material Fragments "
                        "cannot contain transclusions"
                    )
                resource: Resource | None = None
                resource_id: str | None = None
                if input_.kind == "media":
                    resource_id = f"resource:{target.canonical}"
                    reference = (
                        Path(material.content).parent / input_.resource_ref
                    ).as_posix()
                    resource = _resolve_resource(
                        resource_id,
                        reference,
                        project_root,
                    )
                block = Block(
                    id=target.canonical,
                    definition_id=target.canonical,
                    kind=input_.kind,
                    parent_id=None,
                    order=0,
                    role=input_.role or "source-quote",
                    text=input_.text,
                    language=input_.language,
                    depth=input_.source_level if input_.kind == "heading" else 0,
                    items=input_.items,
                    rows=input_.rows,
                    alt_text=input_.alt_text,
                    resource_id=resource_id,
                )
                content_fingerprint = fingerprint_value(
                    {
                        "kind": block.kind,
                        "text": block.text,
                        "language": block.language,
                        "depth": block.depth,
                        "items": block.items,
                        "rows": block.rows,
                        "alt_text": block.alt_text,
                        "resource": (
                            resource.fingerprint if resource is not None else None
                        ),
                    }
                )
                origin_fingerprint = fingerprint_value(
                    {
                        "material_id": material_id,
                        "fragment_id": fragment_id,
                        "source_locator": locator,
                        "source_fingerprint": source_fingerprint,
                        "content_fingerprint": content_fingerprint,
                    }
                )
                origin = MaterialOrigin(
                    material_id=material_id,
                    fragment_id=fragment_id,
                    source_locator=locator,
                    source_fingerprint=source_fingerprint,
                    content_fingerprint=content_fingerprint,
                    fingerprint=origin_fingerprint,
                )
                if target.canonical in values:
                    raise ContentError(
                        "[QG-CONTENT-SOURCE-REFERENCE] duplicate Material "
                        f"Fragment target {target.canonical!r}"
                    )
                values[target.canonical] = TransclusionValue(
                    target=target,
                    block=block,
                    content_fingerprint=content_fingerprint,
                    resource=resource,
                    origin=origin,
                )
    return values


def _material_fragment_chunks(source: str) -> tuple[tuple[str, str], ...]:
    matches = tuple(SOURCE_LOCATOR_ANNOTATION.finditer(source))
    if not matches:
        return (("document", source),) if source.strip() else ()
    chunks: list[tuple[str, str]] = []
    prefix = source[: matches[0].start()]
    if prefix.strip():
        chunks.append(("document", prefix))
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(source)
        locator = match.group("locator").strip()
        fragment_source = source[start:end]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]*", locator):
            raise ContentError(
                "[QG-CONTENT-SOURCE-REFERENCE] invalid Material Source "
                f"locator {locator!r}"
            )
        if fragment_source.strip():
            chunks.append((locator, fragment_source))
    return tuple(chunks)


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
) -> tuple[Template, Content]:
    """Compile one Draft source, bind optional Data Slots, and realize Blocks."""

    template = template or load_template(
        spec,
        project_root,
        template_dirs,
        source=source,
    )
    required_slots = {slot.id for slot in template.slots}
    unknown_overrides = set(spec.slots) - required_slots
    if unknown_overrides:
        raise ContentError(
            "[QG-CONTENT-SLOTS] slot bindings target variables absent from Template: "
            f"{sorted(unknown_overrides)}"
        )
    providers = context_providers or {}
    selected_values: dict[str, Any] = {}
    selected_bindings: list[SlotBinding] = []
    missing: dict[str, str] = {}
    for slot in sorted(required_slots):
        binding_spec = spec.slots.get(slot)
        if binding_spec is not None:
            if binding_spec.value_kind == "diagnostic_set":
                provider = _context_provider(providers, binding_spec.provider)
                if provider is None:
                    missing[slot] = binding_spec.provider
                    continue
                value = provider.value
                provider_kind = provider.kind
                provider_id = provider.id
                provider_fingerprint = provider.fingerprint
            else:
                object_ = objects.get(binding_spec.provider)
                if object_ is None:
                    missing[slot] = binding_spec.provider
                    continue
                if (
                    binding_spec.class_id is not None
                    and object_.class_.id != binding_spec.class_id
                ):
                    raise ContentError(
                        f"[QG-CONTENT-SLOTS] Slot {slot!r} requires Class "
                        f"{binding_spec.class_id!r}, got {object_.class_.id!r}"
                    )
                property_ = (
                    object_.property(binding_spec.property_id or "")
                    if binding_spec.property_id is not None
                    else None
                )
                value = (
                    object_.as_context()
                    if binding_spec.value_kind == "object"
                    else property_.value
                    if property_ is not None
                    else None
                )
                provider_kind = "object"
                provider_id = object_.id
                provider_fingerprint = (
                    property_.fingerprint
                    if property_ is not None
                    else object_.fingerprint
                )
            _validate_slot_value(slot, binding_spec.value_kind, value)
            selected_values[slot] = value
            selected_bindings.append(
                SlotBinding(
                    slot_id=slot,
                    provider_kind=provider_kind,
                    provider_id=provider_id,
                    provider_fingerprint=provider_fingerprint,
                    value_kind=binding_spec.value_kind,
                    property_id=property_.id if property_ is not None else None,
                )
            )
        elif slot in providers:
            provider = providers[slot]
            _validate_slot_value(slot, provider.value_kind, provider.value)
            selected_values[slot] = provider.value
            selected_bindings.append(
                SlotBinding(
                    slot,
                    provider.kind,
                    provider.id,
                    provider.fingerprint,
                    provider.value_kind,
                )
            )
        elif slot in objects:
            object_ = objects[slot]
            selected_values[slot] = object_.as_context()
            selected_bindings.append(
                SlotBinding(
                    slot,
                    "object",
                    slot,
                    object_.fingerprint,
                )
            )
        else:
            missing[slot] = slot
    if missing:
        raise ContentError(
            f"[QG-CONTENT-SLOTS] required Slots have no Object binding: {missing}"
        )
    bindings = tuple(selected_bindings)
    resolved_binding = {binding.slot_id: binding for binding in bindings}
    template = replace(
        template,
        slots=tuple(
            replace(
                slot,
                provider_kind=resolved_binding[slot.id].provider_kind,
                value_kind=resolved_binding[slot.id].value_kind,
                class_id=(
                    objects[resolved_binding[slot.id].provider_id].class_.id
                    if resolved_binding[slot.id].provider_kind == "object"
                    and resolved_binding[slot.id].value_kind == "object"
                    else None
                ),
            )
            for slot in template.slots
        ),
    )
    context = selected_values
    try:
        realized_blocks: list[Block] = []
        realized_resources: list[Resource] = []
        generation_results: list[GenerationResult] = []
        for definition in template.graph.nodes:
            generated_value: str | None = None
            if definition.generation is not None and execute_generators:
                declaration = definition.generation
                configured = (generator_specs or {}).get(declaration.generator_id)
                if configured is None:
                    raise ContentError(
                        "[QG-CONTENT-GENERATION] Generated Block "
                        f"{definition.id!r} selects unknown Generator "
                        f"{declaration.generator_id!r}"
                    )
                generator = (generators or {}).get(configured.handler)
                if generator is None:
                    raise ContentError(
                        "[QG-CONTENT-GENERATION] Generator "
                        f"{declaration.generator_id!r} selects unknown handler "
                        f"{configured.handler!r}"
                    )
                scope = _generation_scope(
                    definition,
                    declaration,
                    selected_values,
                    resolved_binding,
                    objects,
                    tuple(realized_blocks),
                    tuple(realized_resources),
                )
                result = execute_generation(
                    block_id=definition.id,
                    declaration=declaration,
                    generator_handler=configured.handler,
                    generator_version=configured.version,
                    generator_parameters=configured.parameters,
                    generator=generator,
                    scope=scope,
                )
                generation_results.append(result)
                generated_value = result.value
            block, resource = _realize_block(
                definition,
                context,
                template.graph,
                project_root,
                generated_value=generated_value,
                transclusions=transclusions or {},
                bindings=resolved_binding,
                objects=objects,
                reference_targets=reference_targets or {},
            )
            realized_blocks.append(block)
            if resource is not None:
                realized_resources.append(resource)
        blocks = tuple(realized_blocks)
        resources = tuple(realized_resources)
        if len({resource.id for resource in resources}) != len(resources):
            raise ContentError("[QG-CONTENT-RESOURCE] Resource ids must be unique")
        graph = BlockGraph(template.graph.root_id, blocks)
    except Exception as exc:
        if isinstance(exc, ContentError):
            raise
        raise ContentError(
            f"[QG-CONTENT-REALIZATION] Template {template.id!r} failed: {exc}"
        ) from exc
    content_value = {
        "template": [template.id, template.version],
        "bindings": [
            [
                item.slot_id,
                item.provider_kind,
                item.provider_id,
                item.provider_fingerprint,
                item.value_kind,
                item.field_id,
            ]
            for item in bindings
        ],
        "blocks": [
            {
                "id": block.id,
                "definition": block.definition_id,
                "kind": block.kind,
                "parent": block.parent_id,
                "order": block.order,
                "bindings": block.binding_ids,
                "role": block.role,
                "text": block.text,
                "language": block.language,
                "depth": block.depth,
                "items": block.items,
                "rows": block.rows,
                "alt_text": block.alt_text,
                "resource_id": block.resource_id,
                "references": [
                    [
                        reference.kind,
                        reference.path,
                        reference.start,
                        reference.end,
                        reference.text,
                        reference.target,
                        reference.target_kind,
                        reference.target_id,
                        reference.target_fingerprint,
                        reference.lineage,
                    ]
                    for reference in block.references
                ],
                "origin": origin_value(block.origin),
            }
            for block in graph.nodes
        ],
        "resources": [
            [
                resource.id,
                resource.media_type,
                resource.fingerprint,
                resource.source,
            ]
            for resource in resources
        ],
        "generation_results": [
            {
                "block": item.block_id,
                "generator": item.generator_id,
                "scope": item.scope.fingerprint,
                "output": item.output_fingerprint,
                "evidence": [
                    [binding.output, binding.object_id, binding.object_fingerprint]
                    for binding in item.evidence
                ],
                "review": item.review_status,
                "fingerprint": item.fingerprint,
            }
            for item in generation_results
        ],
    }
    return template, Content(
        template.id,
        template.version,
        bindings,
        resources,
        tuple(generation_results),
        graph,
        fingerprint_value(content_value),
    )


def _context_provider(
    providers: dict[str, ContextProvider],
    provider_id: str,
) -> ContextProvider | None:
    direct = providers.get(provider_id)
    if direct is not None:
        return direct
    return next(
        (provider for provider in providers.values() if provider.id == provider_id),
        None,
    )


def _generation_scope(
    definition: BlockDefinition,
    declaration: GenerationDeclaration,
    values: dict[str, Any],
    bindings: dict[str, SlotBinding],
    objects: dict[str, Object],
    realized_blocks: tuple[Block, ...],
    realized_resources: tuple[Resource, ...],
) -> GenerationScope:
    inputs: list[GenerationInput] = []
    unknown_slots = set(declaration.scope_slots) - set(values)
    if unknown_slots:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {definition.id!r} "
            f"selects unknown Scope Slots: {sorted(unknown_slots)}"
        )
    for slot_id in declaration.scope_slots:
        binding = bindings[slot_id]
        source_ids: tuple[str, ...] = ()
        if binding.provider_kind == "object":
            object_ = objects.get(binding.provider_id)
            if object_ is not None:
                source_ids = tuple(
                    source_id for source_id, _ in object_.source_fingerprints
                )
        inputs.append(
            GenerationInput(
                id=f"slot:{slot_id}",
                kind=binding.value_kind,
                value=values[slot_id],
                fingerprint=binding.provider_fingerprint,
                source_ids=source_ids,
            )
        )
    blocks = {block.id: block for block in realized_blocks}
    unknown_blocks = set(declaration.scope_blocks) - set(blocks)
    if unknown_blocks:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {definition.id!r} "
            "can only reference already realized Scope Blocks: "
            f"{sorted(unknown_blocks)}"
        )
    for block_id in declaration.scope_blocks:
        block = blocks[block_id]
        inputs.append(
            GenerationInput(
                id=f"block:{block_id}",
                kind="block",
                value=block,
                fingerprint=fingerprint_value(
                    {
                        "id": block.id,
                        "definition": block.definition_id,
                        "text": block.text,
                        "items": block.items,
                        "rows": block.rows,
                    }
                ),
            )
        )
    resources = {resource.id: resource for resource in realized_resources}
    unknown_resources = set(declaration.scope_resources) - set(resources)
    if unknown_resources:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {definition.id!r} "
            "can only reference already resolved Resources: "
            f"{sorted(unknown_resources)}"
        )
    for resource_id in declaration.scope_resources:
        resource = resources[resource_id]
        inputs.append(
            GenerationInput(
                id=f"resource:{resource_id}",
                kind="resource",
                value=resource,
                fingerprint=resource.fingerprint,
            )
        )
    diagnostic_ids = tuple(declaration.scope_diagnostics)
    diagnostic_sources = [
        value
        for value in values.values()
        if isinstance(value, dict) and isinstance(value.get("instances"), (list, tuple))
    ]
    diagnostics = {
        str(item.get("id")): item
        for source in diagnostic_sources
        for item in source["instances"]
        if isinstance(item, dict) and item.get("id")
    }
    unknown_diagnostics = set(diagnostic_ids) - set(diagnostics)
    if unknown_diagnostics:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {definition.id!r} "
            f"selects unknown Diagnostics: {sorted(unknown_diagnostics)}"
        )
    for diagnostic_id in diagnostic_ids:
        diagnostic = diagnostics[diagnostic_id]
        inputs.append(
            GenerationInput(
                id=f"diagnostic:{diagnostic_id}",
                kind="diagnostic",
                value=diagnostic,
                fingerprint=(
                    str(diagnostic["fingerprint"])
                    if diagnostic.get("fingerprint")
                    else fingerprint_value(diagnostic)
                ),
            )
        )
    return GenerationScope.create(
        slot_ids=declaration.scope_slots,
        block_ids=declaration.scope_blocks,
        resource_ids=declaration.scope_resources,
        diagnostic_ids=diagnostic_ids,
        inputs=tuple(inputs),
    )


def _validate_slot_value(
    slot_id: str,
    value_kind: SlotValueKind,
    value: Any,
) -> None:
    valid = True
    if value_kind == "object":
        valid = isinstance(value, dict)
    elif value_kind == "diagnostic_set":
        valid = isinstance(value, dict)
    elif value_kind == "scalar":
        valid = value is None or isinstance(value, (str, int, float, bool))
    elif value_kind == "rich_text":
        valid = isinstance(value, str)
    elif value_kind == "entity_reference":
        valid = isinstance(value, str) and bool(value)
    elif value_kind == "table_model":
        valid = (
            isinstance(value, (list, tuple))
            and all(isinstance(row, (list, tuple, dict)) for row in value)
        )
    elif value_kind == "chart_specification":
        valid = isinstance(value, dict)
    elif value_kind == "image":
        valid = isinstance(value, (str, Path, Resource, dict))
    elif value_kind == "block":
        valid = isinstance(value, Block)
    elif value_kind == "block_sequence":
        valid = isinstance(value, (list, tuple)) and all(
            isinstance(item, Block) for item in value
        )
    if not valid:
        raise ContentError(
            f"[QG-CONTENT-SLOTS] Slot {slot_id!r} expected "
            f"{value_kind}, got {type(value).__name__}"
        )


def load_template(
    spec: ContentSpec,
    project_root: Path,
    template_dirs: tuple[Path, ...],
    *,
    source: str | None = None,
) -> Template:
    reference = source or spec.drafts[spec.resolved_entry_draft()].source
    source_text = _load_input(reference, project_root, template_dirs)
    if reference.casefold().endswith((".blocks.yaml", ".blocks.yml")):
        return _load_tree_template(
            reference,
            source_text,
            declared_slots=set(spec.slots),
        )
    if any(delimiter in source_text for delimiter in ("{{", "}}", "{%", "%}", "{#", "#}")):
        raise ContentError(
            "[QG-CONTENT-TEMPLATE] unsupported interpolation syntax; "
            "use Wiki Links or Reverse Wiki Links"
        )
    inputs = _parse_input(source_text)
    definitions: list[BlockDefinition] = [
        BlockDefinition("document", "document", "fixed", None, 0)
    ]
    heading_stack: list[tuple[int, str]] = []
    all_slots: set[str] = set()
    for order, item in enumerate(inputs, 1):
        slots = _input_slots(item, declared_slots=set(spec.slots))
        all_slots.update(slots)
        if item.kind == "heading":
            while heading_stack and heading_stack[-1][0] >= item.source_level:
                heading_stack.pop()
            parent_id = heading_stack[-1][1] if heading_stack else "document"
            heading_stack.append((item.source_level, item.id))
        else:
            parent_id = heading_stack[-1][1] if heading_stack else "document"
        definitions.append(
            BlockDefinition(
                id=item.id,
                kind=item.kind,
                realization_mode=(
                    "transcluded"
                    if item.transclusion is not None
                    else
                    "parametric"
                    if slots
                    else "fixed"
                ),
                parent_id=parent_id,
                order=order,
                slot_ids=tuple(sorted(slots)),
                role=item.role,
                text=item.text,
                language=item.language,
                items=item.items,
                rows=item.rows,
                alt_text=item.alt_text,
                resource_ref=item.resource_ref,
                transclusion=item.transclusion,
                literal=item.kind == "code",
            )
        )
    try:
        graph = BlockGraph("document", tuple(definitions))
    except ValueError as exc:
        raise ContentError(f"[QG-CONTENT-GRAPH] {exc}") from exc
    return Template(
        id=reference,
        version=fingerprint_text(source_text),
        slots=tuple(Slot(slot_id) for slot_id in sorted(all_slots)),
        graph=graph,
    )


def _realize_block(
    definition: BlockDefinition,
    context: dict[str, Any],
    graph: BlockGraph[BlockDefinition],
    project_root: Path,
    *,
    generated_value: str | None = None,
    transclusions: dict[str, TransclusionValue],
    bindings: dict[str, SlotBinding],
    objects: dict[str, Object],
    reference_targets: dict[str, ReferenceResolution],
) -> tuple[Block, Resource | None]:
    if definition.kind == "document":
        return (
            Block(
                definition.id,
                definition.id,
                definition.kind,
                definition.parent_id,
                definition.order,
            ),
            None,
        )
    if definition.transclusion is not None:
        target_key = definition.transclusion.canonical
        try:
            selected = transclusions[target_key]
        except KeyError as exc:
            if (
                isinstance(definition.transclusion, MaterialTarget)
                and definition.transclusion.projection is not None
            ):
                try:
                    fragment = transclusions[
                        definition.transclusion.fragment.canonical
                    ]
                except KeyError as fragment_exc:
                    raise ContentError(
                        "[QG-CONTENT-SOURCE-REFERENCE] unresolved source target "
                        f"{target_key!r} in Definition {definition.id!r}"
                    ) from fragment_exc
                selected = _project_material_transclusion(
                    definition.transclusion,
                    fragment,
                )
            else:
                gate = (
                    "QG-CONTENT-SOURCE-REFERENCE"
                    if isinstance(definition.transclusion, MaterialTarget)
                    else "QG-CONTENT-TRANSCLUSION"
                )
                raise ContentError(
                    f"[{gate}] unresolved source target "
                    f"{target_key!r} in Definition {definition.id!r}"
                ) from exc
        target = selected.block
        if target.kind == "document":
            raise ContentError(
                "[QG-CONTENT-TRANSCLUSION] document roots cannot be transcluded"
            )
        resource: Resource | None = None
        resource_id: str | None = None
        if target.resource_id is not None:
            if selected.resource is None:
                raise ContentError(
                    "[QG-CONTENT-TRANSCLUSION] Media target "
                    f"{target_key!r} has no resolved Resource"
                )
            resource_id = f"resource:{definition.id}"
            resource = replace(selected.resource, id=resource_id)
        return (
            Block(
                id=definition.id,
                definition_id=definition.id,
                kind=target.kind,
                parent_id=definition.parent_id,
                order=definition.order,
                binding_ids=(),
                role=definition.role or target.role,
                text=target.text,
                language=target.language,
                depth=_outline_depth(definition, graph, realized_kind=target.kind),
                items=target.items,
                rows=target.rows,
                alt_text=target.alt_text,
                resource_id=resource_id,
                references=target.references,
                origin=selected.origin,
            ),
            resource,
        )
    def render(source: str) -> str:
        return source

    resolve_reference = _context_reference_resolver(
        context,
        bindings,
        objects,
        reference_targets,
    )
    resource: Resource | None = None
    resource_id: str | None = None
    alt_text = ""
    references: list[Reference] = []
    if definition.kind == "media":
        resource_id = f"resource:{definition.id}"
        parsed_alt = parse_inline_references(
            render(definition.alt_text),
            path="alt_text",
            resolve=resolve_reference,
        )
        alt_text = parsed_alt.text
        references.extend(parsed_alt.references)
        resource = _resolve_resource(
            resource_id,
            render(definition.resource_ref),
            project_root,
        )
    rendered_text = (
        generated_value or ""
        if definition.generation is not None
        else render(definition.text)
        if definition.text
        else ""
    )
    parsed_text = (
        InlineText(rendered_text)
        if definition.kind == "code"
        else parse_inline_references(rendered_text, resolve=resolve_reference)
    )
    references.extend(parsed_text.references)
    rendered_items = tuple(render(item) for item in definition.items)
    items: list[str] = []
    for index, item in enumerate(rendered_items):
        parsed_item = parse_inline_references(
            item,
            path=f"items.{index}",
            resolve=resolve_reference,
        )
        items.append(parsed_item.text)
        references.extend(parsed_item.references)
    rendered_rows = tuple(tuple(render(cell) for cell in row) for row in definition.rows)
    rows: list[tuple[str, ...]] = []
    for row_index, row in enumerate(rendered_rows):
        cells: list[str] = []
        for cell_index, cell in enumerate(row):
            parsed_cell = parse_inline_references(
                cell,
                path=f"rows.{row_index}.{cell_index}",
                resolve=resolve_reference,
            )
            cells.append(parsed_cell.text)
            references.extend(parsed_cell.references)
        rows.append(tuple(cells))
    return Block(
        id=definition.id,
        definition_id=definition.id,
        kind=definition.kind,  # type: ignore[arg-type]
        parent_id=definition.parent_id,
        order=definition.order,
        binding_ids=definition.slot_ids,
        role=definition.role,
        text=parsed_text.text,
        language=definition.language,
        depth=_outline_depth(definition, graph),
        items=tuple(items),
        rows=tuple(rows),
        alt_text=alt_text,
        resource_id=resource_id,
        references=tuple(references),
    ), resource


def _project_material_transclusion(
    target: MaterialTarget,
    source: TransclusionValue,
) -> TransclusionValue:
    """Apply a governed, range-checked projection to one Material Fragment."""

    projection = target.projection
    if projection is None:
        return source
    block = source.block
    if isinstance(projection, MaterialTextSpan):
        if block.kind not in {"heading", "paragraph", "code"}:
            raise ContentError(
                "[QG-CONTENT-SOURCE-REFERENCE] Text Span requires a textual "
                f"Material Fragment, got {block.kind!r} for {target.canonical!r}"
            )
        if projection.end > len(block.text):
            raise ContentError(
                "[QG-CONTENT-SOURCE-REFERENCE] Text Span exceeds Material "
                f"Fragment length for {target.canonical!r}"
            )
        projected = replace(block, text=block.text[projection.start : projection.end])
    elif isinstance(projection, MaterialTableCell):
        if block.kind != "table":
            raise ContentError(
                "[QG-CONTENT-SOURCE-REFERENCE] Table Cell requires a table "
                f"Material Fragment, got {block.kind!r} for {target.canonical!r}"
            )
        if projection.row >= len(block.rows):
            raise ContentError(
                "[QG-CONTENT-SOURCE-REFERENCE] Table Cell row exceeds Material "
                f"Fragment bounds for {target.canonical!r}"
            )
        row = block.rows[projection.row]
        if projection.column >= len(row):
            raise ContentError(
                "[QG-CONTENT-SOURCE-REFERENCE] Table Cell column exceeds Material "
                f"Fragment bounds for {target.canonical!r}"
            )
        projected = replace(
            block,
            kind="paragraph",
            text=row[projection.column],
            rows=(),
            role=block.role or "source-quote",
        )
    else:  # pragma: no cover - the union is exhaustive
        raise AssertionError(f"Unsupported Material projection: {projection!r}")
    content_fingerprint = fingerprint_value(
        {
            "target": target.canonical,
            "kind": projected.kind,
            "text": projected.text,
            "language": projected.language,
            "depth": projected.depth,
            "items": projected.items,
            "rows": projected.rows,
            "alt_text": projected.alt_text,
        }
    )
    origin = source.origin
    if not isinstance(origin, MaterialOrigin):
        raise ContentError(
            "[QG-CONTENT-SOURCE-REFERENCE] projected Material Fragment has no "
            f"Material lineage: {target.canonical!r}"
        )
    projected_origin = replace(
        origin,
        content_fingerprint=content_fingerprint,
        fingerprint=fingerprint_value(
            {
                "material_id": origin.material_id,
                "fragment_id": origin.fragment_id,
                "projection": projection.canonical,
                "source_locator": origin.source_locator,
                "source_fingerprint": origin.source_fingerprint,
                "content_fingerprint": content_fingerprint,
            }
        ),
        projection=projection.canonical,
    )
    return TransclusionValue(
        target=target,
        block=projected,
        content_fingerprint=content_fingerprint,
        origin=projected_origin,
    )


def _load_tree_template(
    reference: str,
    source: str,
    *,
    declared_slots: set[str],
) -> Template:
    """Compile an editable Template Block Tree source into a definition graph."""

    try:
        payload = yaml.safe_load(source)
    except yaml.YAMLError as exc:
        raise ContentError(
            f"[QG-CONTENT-TEMPLATE] invalid Block Tree YAML: {exc}"
        ) from exc
    if not isinstance(payload, dict) or str(payload.get("schema_version")) != "1":
        raise ContentError(
            "[QG-CONTENT-TEMPLATE] Block Tree source requires schema_version: '1'"
        )
    raw_blocks = payload.get("blocks")
    if not isinstance(raw_blocks, list) or not raw_blocks:
        raise ContentError(
            "[QG-CONTENT-GRAPH] Block Tree source must define at least one Block"
        )
    definitions: list[BlockDefinition] = [
        BlockDefinition("document", "document", "fixed", None, 0, literal=True)
    ]
    all_slots: set[str] = set()
    allowed_kinds = {
        "heading",
        "paragraph",
        "code",
        "unordered_list",
        "ordered_list",
        "table",
        "media",
        "transclusion",
    }
    allowed_fields = {
        "id",
        "parent_id",
        "kind",
        "role",
        "mode",
        "content",
        "language",
        "alt_text",
        "resource_ref",
        "generation",
        "target",
    }
    for order, raw in enumerate(raw_blocks, 1):
        if not isinstance(raw, dict):
            raise ContentError(
                f"[QG-CONTENT-GRAPH] Block Tree item {order} must be an object"
            )
        unknown_fields = sorted(set(raw) - allowed_fields)
        if unknown_fields:
            raise ContentError(
                f"[QG-CONTENT-GRAPH] Block Tree item {order} has unsupported "
                f"fields: {', '.join(unknown_fields)}"
            )
        block_id = str(raw.get("id", "")).strip()
        kind = str(raw.get("kind", "paragraph")).strip()
        parent_id = str(raw.get("parent_id", "document")).strip()
        mode = str(raw.get("mode", "auto")).strip()
        if not block_id or block_id == "document":
            raise ContentError(
                f"[QG-CONTENT-GRAPH] invalid Block id at item {order}"
            )
        if kind not in allowed_kinds:
            raise ContentError(
                f"[QG-CONTENT-GRAPH] unsupported Block kind {kind!r}"
            )
        if mode not in {"auto", "fixed", "parametric", "generated", "transcluded"}:
            raise ContentError(
                f"[QG-CONTENT-GRAPH] unsupported realization mode {mode!r}"
            )
        if kind == "transclusion" and mode not in {"auto", "transcluded"}:
            raise ContentError(
                f"[QG-CONTENT-TRANSCLUSION] Block {block_id!r} must use "
                "auto or transcluded mode"
            )
        if kind != "transclusion" and mode == "transcluded":
            raise ContentError(
                f"[QG-CONTENT-TRANSCLUSION] mode transcluded requires "
                f"Block kind transclusion at {block_id!r}"
            )
        if kind == "code" and mode not in {"auto", "fixed"}:
            raise ContentError(
                f"[QG-CONTENT-GRAPH] Code Block {block_id!r} must be fixed"
            )
        if mode == "generated" and kind not in {"heading", "paragraph"}:
            raise ContentError(
                f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} "
                "must be a heading or paragraph leaf"
            )
        content = str(raw.get("content", ""))
        transclusion = (
            parse_transclusion_target(str(raw.get("target", "")))
            if kind == "transclusion"
            else None
        )
        if kind != "transclusion" and raw.get("target") is not None:
            raise ContentError(
                f"[QG-CONTENT-TRANSCLUSION] target is only valid for "
                f"Block kind transclusion at {block_id!r}"
            )
        text = content if kind in {"heading", "paragraph", "code"} else ""
        language = str(raw.get("language", "")).strip() if kind == "code" else ""
        items = (
            tuple(line for line in content.splitlines() if line.strip())
            if kind in {"unordered_list", "ordered_list"}
            else ()
        )
        rows = (
            tuple(
                tuple(cell.strip() for cell in line.split("|"))
                for line in content.splitlines()
                if line.strip()
            )
            if kind == "table"
            else ()
        )
        if kind == "table" and rows:
            width = len(rows[0])
            if not width or any(len(row) != width for row in rows):
                raise ContentError(
                    f"[QG-CONTENT-GRAPH] table Block {block_id!r} has "
                    "inconsistent row widths"
                )
        alt_text = str(raw.get("alt_text", content if kind == "media" else ""))
        resource_ref = str(raw.get("resource_ref", ""))
        input_block = _InputBlock(
            id=block_id,
            kind=kind,  # type: ignore[arg-type]
            role=(str(raw["role"]).strip() if raw.get("role") else None),
            text=text,
            language=language,
            items=items,
            rows=rows,
            alt_text=alt_text,
            resource_ref=resource_ref,
            transclusion=transclusion,
        )
        inferred_slots = _input_slots(input_block, declared_slots=declared_slots)
        selected_mode: RealizationMode = (
            "transcluded"
            if transclusion is not None
            else
            "generated"
            if mode == "generated"
            else
            "fixed"
            if mode == "fixed"
            else "parametric"
            if mode == "parametric" or inferred_slots
            else "fixed"
        )
        slots = (
            set()
            if mode == "fixed" or kind in {"code", "transclusion"}
            else inferred_slots
        )
        if kind not in {"code", "transclusion"}:
            slots.update(
                _reference_slot_ids(
                    text,
                    *items,
                    *(cell for row in rows for cell in row),
                    alt_text,
                )
            )
        generation = _generation_declaration(raw, block_id) if mode == "generated" else None
        if raw.get("references") is not None:
            raise ContentError(
                f"[QG-CONTENT-REFERENCE] Block {block_id!r} must declare "
                "Wiki Links and Reverse Wiki Links inline"
            )
        if generation is not None:
            slots.update(generation.scope_slots)
        all_slots.update(slots)
        definitions.append(
            BlockDefinition(
                id=block_id,
                kind=kind,  # type: ignore[arg-type]
                realization_mode=selected_mode,
                parent_id=parent_id,
                order=order,
                slot_ids=tuple(sorted(slots)),
                role=input_block.role,
                text=text,
                language=language,
                items=items,
                rows=rows,
                alt_text=alt_text,
                resource_ref=resource_ref,
                generation=generation,
                transclusion=transclusion,
                literal=mode == "fixed" or (mode == "auto" and not inferred_slots),
                mode_source="inferred" if mode == "auto" else "explicit",
            )
        )
    try:
        graph = BlockGraph("document", tuple(definitions))
    except ValueError as exc:
        raise ContentError(f"[QG-CONTENT-GRAPH] {exc}") from exc
    generated_ids = {
        definition.id
        for definition in graph.nodes
        if definition.generation is not None
    }
    generated_parents = {
        definition.parent_id
        for definition in graph.nodes
        if definition.parent_id in generated_ids
    }
    if generated_parents:
        raise ContentError(
            "[QG-CONTENT-GENERATION] Generated Blocks must be leaves: "
            f"{sorted(generated_parents)}"
        )
    return Template(
        id=reference,
        version=fingerprint_text(source),
        slots=tuple(Slot(slot_id) for slot_id in sorted(all_slots)),
        graph=graph,
    )


def template_tree_document(template: Template) -> dict[str, Any]:
    """Return a source-level Block Tree document suitable for Studio editing."""

    blocks: list[dict[str, Any]] = []
    for definition in template.graph.nodes:
        if definition.kind == "document":
            continue
        if definition.kind == "transclusion":
            content = ""
        elif definition.kind in {"heading", "paragraph", "code"}:
            content = definition.text
        elif definition.kind in {"unordered_list", "ordered_list"}:
            content = "\n".join(definition.items)
        elif definition.kind == "table":
            content = "\n".join("|".join(row) for row in definition.rows)
        else:
            content = definition.alt_text
        mode = (
            "transcluded"
            if definition.transclusion is not None
            else "generated"
            if definition.generation is not None
            else "parametric"
            if definition.slot_ids
            else "fixed"
        )
        blocks.append(
            {
                "id": definition.id,
                "parent_id": definition.parent_id or "document",
                "kind": definition.kind,
                "role": definition.role,
                "mode": mode,
                "content": content,
                **(
                    {"target": definition.transclusion.canonical}
                    if definition.transclusion is not None
                    else {}
                ),
                **(
                    {"language": definition.language}
                    if definition.kind == "code" and definition.language
                    else {}
                ),
                **(
                    {"generation": _generation_document(definition.generation)}
                    if definition.generation is not None
                    else {}
                ),
                **(
                    {"resource_ref": definition.resource_ref}
                    if definition.resource_ref
                    else {}
                ),
            }
        )
    return {
        "schema_version": "1",
        "template_id": template.id,
        "blocks": blocks,
    }


def render_block_tree_markdown(document: dict[str, Any]) -> str:
    """Render a source-level Block Tree as author-facing Markdown."""

    raw_blocks = document.get("blocks")
    if not isinstance(raw_blocks, list):
        raise ContentError("[QG-CONTENT-GRAPH] Block Tree must define Blocks")
    blocks = [item for item in raw_blocks if isinstance(item, dict)]
    by_id = {str(item.get("id", "")): item for item in blocks}
    rendered = []
    for block in blocks:
        source = _render_tree_source_block(block, by_id)
        if source:
            rendered.append(source)
    return "\n\n".join(rendered).rstrip() + "\n"


def update_block_tree_from_markdown(
    document: dict[str, Any],
    source: str,
) -> dict[str, Any]:
    """Reconcile edited Markdown with a Block Tree while preserving identities."""

    if any(delimiter in source for delimiter in ("{{", "}}", "{%", "%}", "{#", "#}")):
        raise ContentError(
            "[QG-CONTENT-TEMPLATE] Markdown source contains unsupported "
            "interpolation syntax; use Wiki Links or Reverse Wiki Links"
        )
    inputs = _parse_input(source)
    raw_blocks = document.get("blocks")
    if not isinstance(raw_blocks, list):
        raise ContentError("[QG-CONTENT-GRAPH] Block Tree must define Blocks")
    existing = [dict(item) for item in raw_blocks if isinstance(item, dict)]
    by_id = {str(item.get("id", "")): item for item in existing}
    old_sources = [_render_tree_source_block(item, by_id) for item in existing]
    new_sources = [_render_input_source_block(item) for item in inputs]
    matches: dict[int, int] = {}
    matcher = SequenceMatcher(None, old_sources, new_sources, autojunk=False)
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(old_end - old_start):
                matches[new_start + offset] = old_start + offset
        elif tag == "replace":
            for offset in range(min(old_end - old_start, new_end - new_start)):
                matches[new_start + offset] = old_start + offset

    used_ids = {str(item.get("id", "")) for item in existing}
    heading_stack: list[tuple[int, str]] = []
    blocks: list[dict[str, Any]] = []
    for index, parsed in enumerate(inputs):
        previous = existing[matches[index]] if index in matches else None
        block_id = (
            str(previous.get("id", ""))
            if previous is not None
            else _new_markdown_block_id(new_sources[index], used_ids)
        )
        used_ids.add(block_id)
        kind = parsed.kind
        if kind == "heading":
            while heading_stack and heading_stack[-1][0] >= parsed.source_level:
                heading_stack.pop()
            parent_id = heading_stack[-1][1] if heading_stack else "document"
            heading_stack.append((parsed.source_level, block_id))
        else:
            parent_id = heading_stack[-1][1] if heading_stack else "document"
        item = dict(previous) if previous is not None else {}
        item.update(
            {
                "id": block_id,
                "parent_id": parent_id,
                "kind": kind,
                "role": (
                    previous.get("role")
                    if previous is not None
                    else _default_block_role(kind, parsed.source_level)
                ),
                "mode": (
                    "transcluded"
                    if parsed.transclusion is not None
                    else previous.get("mode", "auto")
                    if previous is not None
                    else "auto"
                ),
                "content": _input_block_content(parsed),
                **(
                    {"language": parsed.language}
                    if parsed.kind == "code" and parsed.language
                    else {}
                ),
            }
        )
        if kind != "code":
            item.pop("language", None)
        if kind == "media":
            item["resource_ref"] = parsed.resource_ref
        else:
            item.pop("resource_ref", None)
        if parsed.transclusion is not None:
            item["target"] = parsed.transclusion.canonical
        else:
            item.pop("target", None)
        if previous is not None and str(previous.get("kind")) != kind:
            item.pop("generation", None)
            item["mode"] = (
                "transcluded" if parsed.transclusion is not None else "auto"
            )
        blocks.append(item)
    return {
        **dict(document),
        "schema_version": "1",
        "blocks": blocks,
    }


def _render_tree_source_block(
    block: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
) -> str:
    kind = str(block.get("kind", "paragraph"))
    content = str(block.get("content", ""))
    if kind == "transclusion":
        target = parse_transclusion_target(str(block.get("target", "")))
        return f"![[{target.canonical}]]"
    if kind == "heading":
        level = min(_tree_heading_level(block, by_id), 6)
        return f"{'#' * level} {content}".rstrip()
    if kind == "code":
        language = str(block.get("language", "")).strip()
        return f"```{language}\n{content}\n```"
    if kind == "unordered_list":
        return "\n".join(f"- {line}" for line in content.splitlines() if line.strip())
    if kind == "ordered_list":
        return "\n".join(
            f"{index}. {line}"
            for index, line in enumerate(
                (line for line in content.splitlines() if line.strip()),
                1,
            )
        )
    if kind == "table":
        rows = [
            [cell.strip() for cell in line.split("|")]
            for line in content.splitlines()
            if line.strip()
        ]
        if not rows:
            return ""
        header = f"| {' | '.join(rows[0])} |"
        divider = f"| {' | '.join('---' for _ in rows[0])} |"
        body = [f"| {' | '.join(row)} |" for row in rows[1:]]
        return "\n".join([header, divider, *body])
    if kind == "media":
        return f"![{content}]({str(block.get('resource_ref', ''))})"
    return content


def _render_input_source_block(block: _InputBlock) -> str:
    if block.kind == "transclusion":
        if block.transclusion is None:
            raise ContentError(
                "[QG-CONTENT-TRANSCLUSION] transclusion input has no target"
            )
        return f"![[{block.transclusion.canonical}]]"
    if block.kind == "heading":
        return f"{'#' * block.source_level} {block.text}".rstrip()
    if block.kind == "code":
        return f"```{block.language}\n{block.text}\n```"
    if block.kind == "unordered_list":
        return "\n".join(f"- {item}" for item in block.items)
    if block.kind == "ordered_list":
        return "\n".join(f"{index}. {item}" for index, item in enumerate(block.items, 1))
    if block.kind == "table":
        if not block.rows:
            return ""
        header = f"| {' | '.join(block.rows[0])} |"
        divider = f"| {' | '.join('---' for _ in block.rows[0])} |"
        body = [f"| {' | '.join(row)} |" for row in block.rows[1:]]
        return "\n".join([header, divider, *body])
    if block.kind == "media":
        return f"![{block.alt_text}]({block.resource_ref})"
    return block.text


def _input_block_content(block: _InputBlock) -> str:
    if block.kind == "transclusion":
        return ""
    if block.kind in {"heading", "paragraph", "code"}:
        return block.text
    if block.kind in {"unordered_list", "ordered_list"}:
        return "\n".join(block.items)
    if block.kind == "table":
        return "\n".join("|".join(row) for row in block.rows)
    return block.alt_text


def _tree_heading_level(
    block: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
) -> int:
    level = 1
    parent_id = str(block.get("parent_id", "document"))
    seen: set[str] = set()
    while parent_id != "document" and parent_id in by_id and parent_id not in seen:
        seen.add(parent_id)
        parent = by_id[parent_id]
        if parent.get("kind") == "heading":
            level += 1
        parent_id = str(parent.get("parent_id", "document"))
    return level


def _new_markdown_block_id(source: str, used_ids: set[str]) -> str:
    digest = fingerprint_text(source).removeprefix("sha256:")[:12]
    candidate = f"block-{digest}"
    suffix = 2
    while candidate in used_ids:
        candidate = f"block-{digest}-{suffix}"
        suffix += 1
    return candidate


def _default_block_role(kind: str, heading_level: int) -> str | None:
    if kind == "heading":
        return "chapter-heading" if heading_level == 1 else "section-heading"
    if kind in {"unordered_list", "ordered_list"}:
        return "list"
    if kind == "transclusion":
        return None
    return kind


def _generation_declaration(
    raw: dict[str, Any],
    block_id: str,
) -> GenerationDeclaration:
    value = raw.get("generation")
    if not isinstance(value, dict):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} "
            "requires a generation object"
        )
    generator_id = str(value.get("generator", "")).strip()
    instruction = str(value.get("instruction", "")).strip()
    scope = value.get("scope", {})
    if not generator_id or not instruction or not isinstance(scope, dict):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} requires "
            "generator, instruction and scope"
        )

    def identities(name: str) -> tuple[str, ...]:
        selected = scope.get(name, ())
        if not isinstance(selected, (list, tuple)) or any(
            not str(item).strip() for item in selected
        ):
            raise ContentError(
                f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} "
                f"scope.{name} must be a sequence of ids"
            )
        result = tuple(str(item).strip() for item in selected)
        if len(set(result)) != len(result):
            raise ContentError(
                f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} "
                f"scope.{name} contains duplicates"
            )
        return result

    traceability = str(value.get("traceability", "required"))
    review = str(value.get("review", "none"))
    if traceability not in {"optional", "required"}:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} has "
            f"invalid traceability {traceability!r}"
        )
    if review not in {"none", "required"}:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} has "
            f"invalid review policy {review!r}"
        )
    return GenerationDeclaration(
        generator_id=generator_id,
        instruction=instruction,
        scope_slots=identities("slots"),
        scope_blocks=identities("blocks"),
        scope_resources=identities("resources"),
        scope_diagnostics=identities("diagnostics"),
        traceability=traceability,  # type: ignore[arg-type]
        review=review,  # type: ignore[arg-type]
        accepted_output_fingerprint=(
            str(value["accepted_output_fingerprint"])
            if value.get("accepted_output_fingerprint")
            else None
        ),
    )


def _generation_document(
    declaration: GenerationDeclaration,
) -> dict[str, Any]:
    return {
        "generator": declaration.generator_id,
        "instruction": declaration.instruction,
        "scope": {
            "slots": list(declaration.scope_slots),
            "blocks": list(declaration.scope_blocks),
            "resources": list(declaration.scope_resources),
            "diagnostics": list(declaration.scope_diagnostics),
        },
        "output_kind": declaration.output_kind,
        "traceability": declaration.traceability,
        "review": declaration.review,
        **(
            {"accepted_output_fingerprint": declaration.accepted_output_fingerprint}
            if declaration.accepted_output_fingerprint
            else {}
        ),
    }


def _outline_depth(
    definition: BlockDefinition,
    graph: BlockGraph[BlockDefinition],
    *,
    realized_kind: ContentBlockKind | None = None,
) -> int:
    if (realized_kind or definition.kind) != "heading":
        return 0
    depth = 1
    parent_id = definition.parent_id
    while parent_id is not None and parent_id != graph.root_id:
        parent = graph.node(parent_id)
        if parent.kind == "heading":
            depth += 1
        parent_id = parent.parent_id
    return depth


def _input_slots(
    block: _InputBlock,
    *,
    declared_slots: set[str],
) -> set[str]:
    if block.kind == "code":
        return set()
    sources = [block.text] if block.text else []
    sources.extend(block.items)
    sources.extend(cell for row in block.rows for cell in row)
    if block.alt_text:
        sources.append(block.alt_text)
    if block.resource_ref:
        sources.append(block.resource_ref)
    return _reference_slot_ids(*sources, declared_slots=declared_slots)


def _load_input(
    reference: str,
    project_root: Path,
    plugin_dirs: tuple[Path, ...],
) -> str:
    search_dirs = _search_dirs(project_root, plugin_dirs)
    for directory in search_dirs:
        candidate = (directory / reference).resolve()
        try:
            candidate.relative_to(directory)
        except ValueError:
            continue
        if candidate.is_file():
            try:
                return candidate.read_text(encoding="utf-8")
            except OSError as exc:
                raise ContentError(
                    f"[QG-CONTENT-TEMPLATE] cannot read Template {candidate}: {exc}"
                ) from exc
    raise ContentError(
        f"[QG-CONTENT-TEMPLATE] Template {reference!r} not found in "
        f"{[str(item) for item in search_dirs]}"
    )


def _parse_input(source: str) -> tuple[_InputBlock, ...]:
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[_InputBlock] = []
    block_ids: set[str] = set()
    paragraph: list[str] = []
    pending_identity: tuple[str, str | None] | None = None

    def identity() -> tuple[str, str | None]:
        nonlocal pending_identity
        selected = pending_identity or (
            f"block-{len(blocks) + 1:03d}",
            None,
        )
        pending_identity = None
        if selected[0] == "document" or selected[0] in block_ids:
            raise ContentError(
                f"[QG-CONTENT-GRAPH] duplicate or reserved Block id: {selected[0]!r}"
            )
        block_ids.add(selected[0])
        return selected

    def flush_paragraph() -> None:
        if paragraph:
            block_id, role = identity()
            blocks.append(
                _InputBlock(
                    id=block_id,
                    kind="paragraph",
                    role=role,
                    text=" ".join(paragraph),
                )
            )
            paragraph.clear()

    index = 0
    while index < len(lines):
        annotation = BLOCK_ANNOTATION.match(lines[index])
        if annotation:
            flush_paragraph()
            if pending_identity is not None:
                raise ContentError(
                    "[QG-CONTENT-GRAPH] Block annotation has no following Block"
                )
            pending_identity = (
                annotation.group("id"),
                annotation.group("role"),
            )
            index += 1
            continue
        stripped = lines[index].strip()
        if not stripped:
            flush_paragraph()
            index += 1
            continue
        code_fence = CODE_FENCE.match(lines[index])
        if code_fence:
            flush_paragraph()
            block_id, role = identity()
            index += 1
            content: list[str] = []
            while index < len(lines) and lines[index].strip() != "```":
                content.append(lines[index])
                index += 1
            if index >= len(lines):
                raise ContentError(
                    f"[QG-CONTENT-GRAPH] Code Block {block_id!r} has no closing fence"
                )
            blocks.append(
                _InputBlock(
                    id=block_id,
                    kind="code",
                    role=role,
                    text="\n".join(content),
                    language=code_fence.group("language"),
                )
            )
            index += 1
            continue
        transclusion = BLOCK_TRANSCLUSION.match(lines[index])
        if transclusion:
            flush_paragraph()
            block_id, role = identity()
            blocks.append(
                _InputBlock(
                    id=block_id,
                    kind="transclusion",
                    role=role,
                    transclusion=parse_transclusion_target(
                        transclusion.group("target")
                    ),
                )
            )
            index += 1
            continue
        if stripped.startswith("![[") and stripped.endswith("]]"):
            raise ContentError(
                "[QG-CONTENT-TRANSCLUSION] Source transclusion must use "
                "'![[block:<draft-id>#<block-id>]]' or "
                "'![[material:<material-id>#<fragment-id>]]' on its own line"
            )
        heading = HEADING.match(lines[index])
        if heading:
            flush_paragraph()
            block_id, role = identity()
            blocks.append(
                _InputBlock(
                    id=block_id,
                    kind="heading",
                    role=role,
                    text=heading.group(2),
                    source_level=len(heading.group(1)),
                )
            )
            index += 1
            continue
        media = MEDIA.match(lines[index])
        if media:
            flush_paragraph()
            block_id, role = identity()
            blocks.append(
                _InputBlock(
                    id=block_id,
                    kind="media",
                    role=role,
                    alt_text=media.group("alt"),
                    resource_ref=media.group("resource"),
                )
            )
            index += 1
            continue
        if _starts_table(lines, index):
            flush_paragraph()
            block_id, role = identity()
            rows, index = _parse_table(lines, index)
            blocks.append(_InputBlock(block_id, "table", role=role, rows=rows))
            continue
        unordered = UNORDERED.match(lines[index])
        ordered = ORDERED.match(lines[index])
        if unordered or ordered:
            flush_paragraph()
            pattern = UNORDERED if unordered else ORDERED
            items: list[str] = []
            while index < len(lines):
                match = pattern.match(lines[index])
                if not match:
                    break
                items.append(match.group(1))
                index += 1
            block_id, role = identity()
            blocks.append(
                _InputBlock(
                    block_id,
                    "unordered_list" if unordered else "ordered_list",
                    role=role,
                    items=tuple(items),
                )
            )
            continue
        paragraph.append(stripped)
        index += 1
    flush_paragraph()
    if pending_identity is not None:
        raise ContentError("[QG-CONTENT-GRAPH] Block annotation has no following Block")
    if not blocks:
        raise ContentError("[QG-CONTENT-GRAPH] Template must define at least one Block")
    return tuple(blocks)


def _starts_table(lines: list[str], index: int) -> bool:
    return (
        index + 1 < len(lines)
        and "|" in lines[index]
        and _is_table_divider(lines[index + 1])
    )


def _is_table_divider(line: str) -> bool:
    cells = _split_row(line)
    return bool(cells) and all(TABLE_DIVIDER_CELL.fullmatch(cell) for cell in cells)


def _parse_table(
    lines: list[str], index: int
) -> tuple[tuple[tuple[str, ...], ...], int]:
    header = _split_row(lines[index])
    index += 2
    rows = [header]
    while index < len(lines) and "|" in lines[index] and lines[index].strip():
        row = _split_row(lines[index])
        if len(row) != len(header):
            raise ContentError(
                f"[QG-CONTENT-GRAPH] table row has {len(row)} cells; "
                f"expected {len(header)}"
            )
        rows.append(row)
        index += 1
    return tuple(rows), index


def _split_row(line: str) -> tuple[str, ...]:
    value = line.strip()
    if value.startswith("|"):
        value = value[1:]
    if value.endswith("|"):
        value = value[:-1]
    return tuple(cell.strip() for cell in value.split("|"))


def _search_dirs(project_root: Path, plugin_dirs: tuple[Path, ...]) -> tuple[Path, ...]:
    candidates = (project_root, project_root / "templates", *plugin_dirs)
    unique: list[Path] = []
    for candidate in candidates:
        path = Path(candidate).resolve()
        if path.is_dir() and path not in unique:
            unique.append(path)
    return tuple(unique)


def _resolve_resource(resource_id: str, reference: str, project_root: Path) -> Resource:
    path = (project_root / reference).resolve()
    try:
        path.relative_to(project_root)
    except ValueError as exc:
        raise ContentError(
            f"[QG-CONTENT-RESOURCE] Resource escapes project: {reference}"
        ) from exc
    if not path.is_file():
        raise ContentError(f"[QG-CONTENT-RESOURCE] Resource not found: {path}")
    media_type = (
        "image/x-emf"
        if path.suffix.casefold() == ".emf"
        else mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    )
    if not media_type.startswith("image/"):
        raise ContentError(
            f"[QG-CONTENT-RESOURCE] initial Media Block requires an image: {path}"
        )
    try:
        payload = path.read_bytes()
    except OSError as exc:
        raise ContentError(f"[QG-CONTENT-RESOURCE] cannot read Resource {path}: {exc}") from exc
    return Resource(
        id=resource_id,
        media_type=media_type,
        path=path,
        fingerprint=fingerprint_bytes(payload),
        source=reference,
    )
