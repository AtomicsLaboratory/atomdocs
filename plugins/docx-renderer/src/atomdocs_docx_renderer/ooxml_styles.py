"""Resolve DOCX template styles and Content object bindings."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from lxml import etree

from atomdocs import Block, PresentationError
from atomdocs_docx_renderer.ooxml_namespaces import NS, w

@dataclass(frozen=True, slots=True)
class StyleMap:
    blocks: dict[str, str]
    fonts: dict[str, str]
    native_styles: dict[str, str]

    def font_for(self, style_id: str) -> str:
        return self.fonts.get(style_id, "")

    def style_for(self, block: Block) -> str:
        try:
            return self.blocks[block.id]
        except KeyError as exc:
            raise PresentationError(
                f"DOCX Block {block.id!r} has no lowered registered Style"
            ) from exc

    def native_style(self, requested: str) -> str:
        try:
            return self.native_styles[requested.casefold()]
        except KeyError as exc:
            raise PresentationError(
                f"DOCX template has no registered native style {requested!r}"
            ) from exc


def resolve_styles(
    styles_payload: bytes,
    blocks: tuple[Block, ...],
    block_styles: dict[str, str],
) -> StyleMap:
    root = etree.fromstring(styles_payload)
    known: dict[str, str] = {}
    style_nodes: dict[str, etree._Element] = {}
    for style in root.xpath("./w:style", namespaces=NS):
        style_id = style.get(w("styleId"), "")
        names = style.xpath("./w:name/@w:val", namespaces=NS)
        if style_id:
            style_nodes[style_id] = style
            known[style_id] = style_id
            known[style_id.casefold()] = style_id
            if names:
                known[names[0]] = style_id
                known[names[0].casefold()] = style_id

    expected = {block.id for block in blocks}
    if set(block_styles) != expected:
        raise PresentationError(
            "DOCX registered Style coverage does not match Content Blocks"
        )
    resolved: dict[str, str] = {}
    for block_id, requested_style in block_styles.items():
        native = known.get(requested_style) or known.get(requested_style.casefold())
        if native is None:
            raise PresentationError(
                f"DOCX template has no registered native style {requested_style!r} "
                f"for Block {block_id!r}"
            )
        resolved[block_id] = native
    selected_ids = set(resolved.values())
    return StyleMap(
        blocks=resolved,
        fonts={
            selected_id: _style_font(selected_id, style_nodes, root)
            for selected_id in sorted(selected_ids)
        },
        native_styles={key.casefold(): value for key, value in known.items()},
    )

def _style_font(
    style_id: str,
    style_nodes: dict[str, etree._Element],
    styles_root: etree._Element,
) -> str:
    visited: set[str] = set()
    current = style_nodes.get(style_id)
    while current is not None and style_id not in visited:
        visited.add(style_id)
        fonts = current.find("./w:rPr/w:rFonts", NS)
        if fonts is not None:
            for attribute in ("eastAsia", "ascii", "hAnsi"):
                value = fonts.get(w(attribute))
                if value:
                    return value
        parents = current.xpath("./w:basedOn/@w:val", namespaces=NS)
        if not parents:
            break
        style_id = parents[0]
        current = style_nodes.get(style_id)

    defaults = styles_root.find("./w:docDefaults/w:rPrDefault/w:rPr/w:rFonts", NS)
    if defaults is not None:
        for attribute in ("eastAsia", "ascii", "hAnsi"):
            value = defaults.get(w(attribute))
            if value:
                return value
    return ""
