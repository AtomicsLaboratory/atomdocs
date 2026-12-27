"""Immutable Content domain models and stable source target identities."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Generic, Literal, TypeVar

from atomdocs.content_references import Reference
from atomdocs.contracts import SlotValueKind
from atomdocs.errors import ContentError
from atomdocs.generation import GenerationDeclaration, GenerationResult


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
    segment_id: str | None = None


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
