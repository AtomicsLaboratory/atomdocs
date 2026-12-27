"""Create isolated Word numbering instances for list Blocks."""

from __future__ import annotations

from typing import Any

from lxml import etree

from atomdocs import Block, PresentationError
from atomdocs_docx_renderer.ooxml_namespaces import NS, _xml, w

def create_list_numbering(
    numbering_payload: bytes,
    styles_payload: bytes,
    blocks: tuple[Block, ...],
    physical_properties: dict[str, dict[str, Any]],
) -> tuple[bytes, dict[str, int]]:
    """Create one real Word numbering instance for each configured List Block."""

    numbering_root = etree.fromstring(numbering_payload)
    styles_root = etree.fromstring(styles_payload)
    known_styles = _known_style_nodes(styles_root)
    existing_ids = [
        int(value)
        for value in numbering_root.xpath("./w:num/@w:numId", namespaces=NS)
        if str(value).isdigit()
    ]
    next_id = max(existing_ids, default=0) + 1
    result: dict[str, int] = {}
    for block in blocks:
        if block.kind not in {"ordered_list", "unordered_list"}:
            continue
        numbering = physical_properties.get(block.id, {}).get("numbering")
        if numbering is None:
            continue
        if not isinstance(numbering, dict):
            raise PresentationError(
                f"DOCX numbering properties for {block.id!r} must be an object"
            )
        unknown = set(numbering) - {"source_style", "restart", "level"}
        if unknown:
            raise PresentationError(
                f"unknown DOCX numbering properties for {block.id!r}: "
                f"{sorted(unknown)}"
            )
        source_style = numbering.get("source_style")
        if not isinstance(source_style, str) or not source_style.strip():
            raise PresentationError(
                f"DOCX numbering source_style for {block.id!r} must be non-empty"
            )
        restart = numbering.get("restart", "block")
        if restart != "block":
            raise PresentationError(
                f"DOCX numbering restart for {block.id!r} must be 'block'"
            )
        style_node = known_styles.get(source_style)
        if style_node is None:
            style_node = known_styles.get(source_style.casefold())
        if style_node is None:
            raise PresentationError(
                f"DOCX template has no numbering source style {source_style!r}"
            )
        source_num_id = _style_num_id(style_node, known_styles)
        source_nums = numbering_root.xpath(
            f'./w:num[@w:numId="{source_num_id}"]',
            namespaces=NS,
        )
        if len(source_nums) != 1:
            raise PresentationError(
                f"DOCX numbering source style {source_style!r} references "
                f"missing numId {source_num_id}"
            )
        abstract_ids = source_nums[0].xpath(
            "./w:abstractNumId/@w:val",
            namespaces=NS,
        )
        if len(abstract_ids) != 1:
            raise PresentationError(
                f"DOCX numbering source numId {source_num_id} has no abstractNumId"
            )
        instance = etree.SubElement(numbering_root, w("num"))
        instance.set(w("numId"), str(next_id))
        abstract = etree.SubElement(instance, w("abstractNumId"))
        abstract.set(w("val"), str(abstract_ids[0]))
        override = etree.SubElement(instance, w("lvlOverride"))
        override.set(w("ilvl"), "0")
        start = etree.SubElement(override, w("startOverride"))
        start.set(w("val"), "1")
        result[block.id] = next_id
        next_id += 1
    return _xml(numbering_root), result


def _known_style_nodes(
    styles_root: etree._Element,
) -> dict[str, etree._Element]:
    known: dict[str, etree._Element] = {}
    for style in styles_root.xpath("./w:style", namespaces=NS):
        style_id = style.get(w("styleId"), "")
        names = style.xpath("./w:name/@w:val", namespaces=NS)
        if style_id:
            known[style_id] = style
            known[style_id.casefold()] = style
            if names:
                known[str(names[0])] = style
                known[str(names[0]).casefold()] = style
    return known


def _style_num_id(
    style: etree._Element,
    known_styles: dict[str, etree._Element],
) -> int:
    visited: set[str] = set()
    current = style
    while current is not None:
        style_id = current.get(w("styleId"), "")
        if style_id in visited:
            break
        visited.add(style_id)
        values = current.xpath("./w:pPr/w:numPr/w:numId/@w:val", namespaces=NS)
        if values and str(values[0]).isdigit():
            return int(values[0])
        parents = current.xpath("./w:basedOn/@w:val", namespaces=NS)
        current = known_styles.get(str(parents[0])) if parents else None
    raise PresentationError(
        f"DOCX numbering source style {style.get(w('styleId'), '')!r} has no numId"
    )
