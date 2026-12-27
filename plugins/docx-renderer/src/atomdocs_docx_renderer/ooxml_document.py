"""Place lowered Content into explicitly bound native OOXML elements."""

from __future__ import annotations

import copy
from typing import Any

from lxml import etree

from atomdocs import Block, PresentationError
from atomdocs_docx_renderer.ooxml_inline import InlineContext, build_inline_context
from atomdocs_docx_renderer.ooxml_namespaces import NS, w
from atomdocs_docx_renderer.ooxml_paragraphs import (
    _image_paragraph,
    _image_properties,
    _paragraph,
    _paragraph_properties,
)
from atomdocs_docx_renderer.ooxml_styles import StyleMap
from atomdocs_docx_renderer.ooxml_tables import _table

_PAGE_SIZES_TWIPS: dict[str, tuple[int, int]] = {
    "A4": (11906, 16838),
    "A3": (16838, 23811),
    "LETTER": (12240, 15840),
}

def replace_native_slots(
    story_payload: bytes,
    blocks: tuple[Block, ...],
    native_slots: tuple[dict[str, Any], ...],
    native_bindings: dict[str, str],
    styles: StyleMap,
    media_relationships: dict[str, str] | None = None,
    physical_properties: dict[str, dict[str, Any]] | None = None,
    numbering_ids: dict[str, int] | None = None,
    *,
    media_dimensions: dict[str, tuple[int, int]] | None = None,
    part: str = "word/document.xml",
    require_complete: bool = True,
) -> bytes:
    """Materialize Content into normalized native elements without rebuilding the form."""

    parser = etree.XMLParser(remove_blank_text=False, resolve_entities=False)
    root = etree.fromstring(story_payload, parser=parser)
    body = root.find(".//w:body", NS)
    if part == "word/document.xml" and body is None:
        raise PresentationError("DOCX template has no document body")
    block_by_id = {block.id: block for block in blocks}
    target_nodes = {
        binding_id: _native_target(root, binding_id, target, part)
        for binding_id, target in native_bindings.items()
        if target.startswith(f"{part}::")
    }
    consumed: set[str] = set()
    prepared: list[tuple[dict[str, Any], tuple[Block, ...]]] = []
    for slot in native_slots:
        mode = str(slot.get("mode", ""))
        selected = _slot_blocks(slot, blocks, block_by_id)
        if mode not in {"preserve", "range", "table", "text"}:
            raise PresentationError(f"unsupported DOCX native slot mode: {mode!r}")
        duplicates = consumed.intersection(block.id for block in selected)
        if duplicates:
            raise PresentationError(
                f"Content Blocks have multiple DOCX native slots: {sorted(duplicates)}"
            )
        consumed.update(block.id for block in selected)
        prepared.append((slot, selected))
    missing = set(block_by_id) - consumed
    if require_complete and missing:
        raise PresentationError(
            "Content Blocks have no DOCX native slot: " f"{sorted(missing)}"
        )

    usable_width = _usable_width(body) if body is not None else 9360
    usable_height_emu = _usable_height_emu(body) if body is not None else None
    base_sect_pr = _base_section_properties(body) if body is not None else None
    inline_context = build_inline_context(blocks, physical_properties)
    props_map = physical_properties or {}
    media_dims = media_dimensions or {}
    for slot, selected in prepared:
        mode = str(slot["mode"])
        if mode == "preserve":
            node = _bound_node(target_nodes, str(slot["target"]))
            expected = _canonical_preserved_text(_block_plain_text(selected[0]))
            actual = _canonical_preserved_text(_element_text(node))
            if actual != expected:
                raise PresentationError(
                    "preserved DOCX native element does not match Content Block "
                    f"{selected[0].id!r}: {actual!r} != {expected!r}"
                )
            continue
        if mode == "table":
            node = _bound_node(target_nodes, str(slot["target"]))
            if etree.QName(node).localname != "tbl":
                raise PresentationError("DOCX native table slot target is not a table")
            _fill_native_table(node, selected[0])
            continue
        if mode == "text":
            node = _bound_node(target_nodes, str(slot["target"]))
            _set_native_text(node, _block_plain_text(selected[0]))
            continue
        start = _bound_node(target_nodes, str(slot["target_start"]))
        end = _bound_node(target_nodes, str(slot["target_end"]))
        parent = start.getparent()
        if parent is None or end.getparent() is not parent:
            raise PresentationError(
                "DOCX native range boundaries must share one story container"
            )
        start_index = parent.index(start)
        end_index = parent.index(end)
        if end_index < start_index:
            raise PresentationError("DOCX native range boundaries are reversed")
        for node in list(parent)[start_index : end_index + 1]:
            parent.remove(node)
        nodes: list[etree._Element] = []
        active_section: tuple[str, str] | None = None  # (orientation, page_size)
        for block in selected:
            block_props = props_map.get(block.id, {})
            desired_section = (
                _block_section_spec(block_props)
                if part == "word/document.xml" and base_sect_pr is not None
                else None
            )
            if desired_section != active_section:
                if active_section is not None and base_sect_pr is not None:
                    # Close the active landscape/custom section back to portrait
                    nodes.append(
                        _section_break_paragraph(
                            _make_section_properties(
                                base_sect_pr,
                                orientation=active_section[0],
                                page_size=active_section[1],
                            )
                        )
                    )
                if desired_section is not None and base_sect_pr is not None:
                    # Close the preceding portrait section before entering custom section
                    nodes.append(
                        _section_break_paragraph(copy.deepcopy(base_sect_pr))
                    )
                active_section = desired_section

            if active_section is not None and base_sect_pr is not None:
                eff_width, eff_height_emu = _section_usable_dimensions(
                    base_sect_pr,
                    orientation=active_section[0],
                    page_size=active_section[1],
                )
            else:
                eff_width, eff_height_emu = usable_width, usable_height_emu

            nodes.extend(
                _block_nodes(
                    block,
                    styles,
                    eff_width,
                    media_relationships or {},
                    block_props,
                    (numbering_ids or {}).get(block.id),
                    media_dimensions=media_dims,
                    usable_height_emu=eff_height_emu,
                    inline_context=inline_context,
                )
            )
        if active_section is not None and base_sect_pr is not None:
            nodes.append(
                _section_break_paragraph(
                    _make_section_properties(
                        base_sect_pr,
                        orientation=active_section[0],
                        page_size=active_section[1],
                    )
                )
            )
        for offset, node in enumerate(nodes):
            parent.insert(start_index + offset, node)

    return etree.tostring(
        root,
        encoding="UTF-8",
        xml_declaration=True,
        standalone=True,
    )


def _slot_blocks(
    slot: dict[str, Any],
    blocks: tuple[Block, ...],
    block_by_id: dict[str, Block],
) -> tuple[Block, ...]:
    mode = str(slot.get("mode", ""))
    if mode in {"preserve", "table", "text"}:
        block_id = str(slot.get("block", ""))
        try:
            selected = (block_by_id[block_id],)
        except KeyError as exc:
            raise PresentationError(
                f"DOCX native slot selects unknown Content Block {block_id!r}"
            ) from exc
        if mode == "table" and selected[0].kind != "table":
            raise PresentationError("DOCX native table slot requires a table Block")
        return selected
    if mode == "range":
        first = str(slot.get("from_block", ""))
        last = str(slot.get("through_block", ""))
        ids = [block.id for block in blocks]
        try:
            start = ids.index(first)
            end = ids.index(last)
        except ValueError as exc:
            raise PresentationError(
                f"DOCX native range selects unknown Content Block: {first!r}, {last!r}"
            ) from exc
        if end < start:
            raise PresentationError("DOCX native Content Block range is reversed")
        return blocks[start : end + 1]
    return ()


def validate_native_slot_coverage(
    blocks: tuple[Block, ...], native_slots: tuple[dict[str, Any], ...]
) -> None:
    block_by_id = {block.id: block for block in blocks}
    consumed: set[str] = set()
    for slot in native_slots:
        selected = _slot_blocks(slot, blocks, block_by_id)
        duplicates = consumed.intersection(block.id for block in selected)
        if duplicates:
            raise PresentationError(
                f"Content Blocks have multiple DOCX native slots: {sorted(duplicates)}"
            )
        consumed.update(block.id for block in selected)
    missing = set(block_by_id) - consumed
    if missing:
        raise PresentationError(
            "Content Blocks have no DOCX native slot: " f"{sorted(missing)}"
        )


def _native_target(
    root: etree._Element,
    binding_id: str,
    target: str,
    part: str,
) -> etree._Element:
    target_part, separator, xpath = target.partition("::")
    if not separator or target_part != part:
        raise PresentationError(
            f"native binding {binding_id!r} does not address {part}: {target!r}"
        )
    matches = root.xpath(xpath, namespaces=NS)
    if len(matches) != 1 or not isinstance(matches[0], etree._Element):
        raise PresentationError(
            f"native binding {binding_id!r} must resolve exactly once"
        )
    return matches[0]


def _bound_node(
    target_nodes: dict[str, etree._Element], binding_id: str
) -> etree._Element:
    try:
        return target_nodes[binding_id]
    except KeyError as exc:
        raise PresentationError(
            f"DOCX native slot selects unknown document binding {binding_id!r}"
        ) from exc


def _fill_native_table(table: etree._Element, block: Block) -> None:
    rows = table.findall("./w:tr", NS)
    if len(rows) != len(block.rows):
        raise PresentationError(
            f"native DOCX table row count {len(rows)} does not match "
            f"Content Block {block.id!r} row count {len(block.rows)}"
        )
    for row_index, (row, values) in enumerate(zip(rows, block.rows, strict=True)):
        column = 0
        for cell in row.findall("./w:tc", NS):
            span_node = cell.find("./w:tcPr/w:gridSpan", NS)
            span = int(span_node.get(w("val"), "1")) if span_node is not None else 1
            if column >= len(values):
                raise PresentationError(
                    f"native DOCX table {block.id!r} row {row_index} exceeds "
                    "the logical Content columns"
                )
            value = str(values[column])
            merge = cell.find("./w:tcPr/w:vMerge", NS)
            continuing_merge = merge is not None and merge.get(w("val")) != "restart"
            if not continuing_merge or value.strip():
                _set_native_cell_value(cell, value)
            column += span
        if column != len(values):
            raise PresentationError(
                f"native DOCX table {block.id!r} row {row_index} has {column} "
                f"logical columns; Content has {len(values)}"
            )


def _set_native_cell_value(cell: etree._Element, value: str) -> None:
    symbols = cell.findall(".//w:sym", NS)
    if symbols:
        _set_native_checkboxes(cell, value)
        return
    paragraphs = cell.findall("./w:p", NS)
    paragraph = paragraphs[0] if paragraphs else etree.SubElement(cell, w("p"))
    paragraph_properties = paragraph.find("./w:pPr", NS)
    run_properties = paragraph.find(".//w:rPr", NS)
    preserved_paragraph = (
        copy.deepcopy(paragraph_properties)
        if paragraph_properties is not None
        else None
    )
    preserved_run = copy.deepcopy(run_properties) if run_properties is not None else None
    paragraph[:] = []
    if preserved_paragraph is not None:
        paragraph.append(preserved_paragraph)
    run = etree.SubElement(paragraph, w("r"))
    if preserved_run is not None:
        run.append(preserved_run)
    text = etree.SubElement(run, w("t"))
    if value[:1].isspace() or value[-1:].isspace():
        text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    text.text = value
    for extra in paragraphs[1:]:
        cell.remove(extra)


def _set_native_text(node: etree._Element, value: str) -> None:
    local = etree.QName(node).localname
    if local == "p":
        _set_native_paragraph_value(node, value)
        return
    if local == "r":
        _set_native_run_value(node, value)
        return
    if local not in {"fldSimple", "hyperlink", "sdt", "ins"}:
        raise PresentationError(
            f"DOCX native text slot does not support element {local!r}"
        )
    runs = list(node.iter(w("r")))
    if not runs:
        run = etree.SubElement(node, w("r"))
        _set_native_run_value(run, value)
        return
    _set_native_run_value(runs[0], value)
    for extra in runs[1:]:
        parent = extra.getparent()
        if parent is not None:
            parent.remove(extra)


def _set_native_paragraph_value(paragraph: etree._Element, value: str) -> None:
    properties = paragraph.find("./w:pPr", NS)
    first_run = paragraph.find(".//w:r", NS)
    run_properties = first_run.find("./w:rPr", NS) if first_run is not None else None
    preserved_paragraph = copy.deepcopy(properties) if properties is not None else None
    preserved_run = copy.deepcopy(run_properties) if run_properties is not None else None
    paragraph[:] = []
    if preserved_paragraph is not None:
        paragraph.append(preserved_paragraph)
    run = etree.SubElement(paragraph, w("r"))
    if preserved_run is not None:
        run.append(preserved_run)
    _append_native_text(run, value)


def _set_native_run_value(run: etree._Element, value: str) -> None:
    properties = run.find("./w:rPr", NS)
    preserved = copy.deepcopy(properties) if properties is not None else None
    run[:] = []
    if preserved is not None:
        run.append(preserved)
    _append_native_text(run, value)


def _append_native_text(run: etree._Element, value: str) -> None:
    lines = value.split("\n")
    for index, line in enumerate(lines):
        if index:
            etree.SubElement(run, w("br"))
        text = etree.SubElement(run, w("t"))
        if line[:1].isspace() or line[-1:].isspace():
            text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        text.text = line


def _set_native_checkboxes(cell: etree._Element, value: str) -> None:
    runs = cell.findall(".//w:r", NS)
    normalized = value.replace("[x]", "☒").replace("[X]", "☒").replace("[ ]", "☐")
    for index, run in enumerate(runs):
        symbol = run.find("./w:sym", NS)
        if symbol is None:
            continue
        label_parts: list[str] = []
        for candidate in runs[index + 1 :]:
            if candidate.find("./w:sym", NS) is not None:
                break
            label_parts.extend(candidate.xpath("./w:t/text()", namespaces=NS))
        label = "".join(label_parts).strip()
        selected = bool(label) and (
            f"☒{label}" in normalized
            or f"☒ {label}" in normalized
            or label in normalized.replace("☐" + label, "")
        )
        symbol.set(w("char"), "0052" if selected else "00A3")


def _block_plain_text(block: Block) -> str:
    if block.kind in {"heading", "paragraph", "code"}:
        return block.text
    if block.kind in {"ordered_list", "unordered_list"}:
        return "".join(block.items)
    return ""


def _element_text(node: etree._Element) -> str:
    return "".join(node.xpath(".//w:t/text()", namespaces=NS))


def _canonical_preserved_text(value: str) -> str:
    return value.replace("\u200b", "").replace("\ufeff", "").strip()


def _block_nodes(
    block: Block,
    styles: StyleMap,
    usable_width: int,
    media_relationships: dict[str, str],
    physical_properties: dict[str, Any],
    numbering_id: int | None,
    *,
    media_dimensions: dict[str, tuple[int, int]] | None = None,
    usable_height_emu: int | None = None,
    inline_context: InlineContext | None = None,
) -> list[etree._Element]:
    bookmark_name = (
        inline_context.ref_bookmarks.get(block.id)
        if inline_context is not None
        else None
    )
    auto_number = physical_properties.get("auto_number")
    if auto_number is not None and not isinstance(auto_number, dict):
        raise PresentationError(
            f"DOCX auto_number for {block.id!r} must be an object"
        )
    if block.kind == "heading":
        paragraph_properties = _paragraph_properties(
            physical_properties,
            allowed_root_keys={"paragraph", "section", "orientation", "page_size", "auto_number"},
            block_kind=block.kind,
        )
        style_id = styles.style_for(block)
        return [
            _paragraph(
                block.text,
                style_id,
                paragraph_properties=paragraph_properties,
                inline_context=inline_context,
                bookmark_name=bookmark_name,
                auto_number=auto_number,
            )
        ]
    if block.kind == "paragraph":
        paragraph_properties = _paragraph_properties(
            physical_properties,
            allowed_root_keys={"paragraph", "section", "orientation", "page_size", "auto_number"},
            block_kind=block.kind,
        )
        style_id = styles.style_for(block)
        return [
            _paragraph(
                block.text,
                style_id,
                paragraph_properties=paragraph_properties,
                inline_context=inline_context,
                bookmark_name=bookmark_name,
                auto_number=auto_number,
            )
        ]
    if block.kind == "code":
        paragraph_properties = _paragraph_properties(
            physical_properties,
            allowed_root_keys={"paragraph", "section", "orientation", "page_size"},
            block_kind=block.kind,
        )
        style_id = styles.style_for(block)
        return [
            _paragraph(
                line or " ",
                style_id,
                font="Courier New",
                paragraph_properties=paragraph_properties,
                parse_inline=False,
            )
            for line in block.text.splitlines() or [""]
        ]
    if block.kind == "unordered_list":
        paragraph_properties = _paragraph_properties(
            physical_properties,
            allowed_root_keys={"literal_marker", "numbering", "paragraph", "section", "orientation", "page_size"},
            block_kind=block.kind,
        )
        literal_marker = _literal_list_marker(physical_properties, ordered=False)
        base_level = _base_list_level(physical_properties)
        style_id = styles.style_for(block)
        result_nodes: list[etree._Element] = []
        for item in block.items:
            rel_level, clean_item = _split_list_item_level(item)
            level = min(8, base_level + rel_level)
            item_props = _list_level_paragraph_properties(paragraph_properties, level, has_numbering=numbering_id is not None)
            marker = ("◦" if level > 0 else literal_marker) if literal_marker else ""
            result_nodes.append(
                _paragraph(
                    f"{marker} {clean_item}" if marker else clean_item,
                    style_id,
                    numbering_id=numbering_id,
                    numbering_level=level,
                    paragraph_properties=item_props,
                    inline_context=inline_context,
                )
            )
        return result_nodes
    if block.kind == "ordered_list":
        paragraph_properties = _paragraph_properties(
            physical_properties,
            allowed_root_keys={"literal_marker", "numbering", "paragraph", "section", "orientation", "page_size"},
            block_kind=block.kind,
        )
        literal_marker = _literal_list_marker(physical_properties, ordered=True)
        base_level = _base_list_level(physical_properties)
        style_id = styles.style_for(block)
        result_nodes = []
        level_counters: dict[int, int] = {}
        for item in block.items:
            rel_level, clean_item = _split_list_item_level(item)
            level = min(8, base_level + rel_level)
            level_counters[level] = level_counters.get(level, 0) + 1
            for deeper in [k for k in level_counters if k > level]:
                del level_counters[deeper]
            item_props = _list_level_paragraph_properties(paragraph_properties, level, has_numbering=numbering_id is not None)
            prefix = f"{level_counters[level]}. " if literal_marker else ""
            result_nodes.append(
                _paragraph(
                    f"{prefix}{clean_item}",
                    style_id,
                    numbering_id=numbering_id,
                    numbering_level=level,
                    paragraph_properties=item_props,
                    inline_context=inline_context,
                )
            )
        return result_nodes
    if block.kind == "table":
        return [
            _table(
                block.rows,
                styles,
                usable_width,
                styles.style_for(block),
                physical_properties,
                inline_context=inline_context,
            )
        ]
    if block.kind == "media":
        paragraph_properties = _paragraph_properties(
            physical_properties,
            allowed_root_keys={"image", "paragraph", "section", "orientation", "page_size"},
            block_kind=block.kind,
        )
        image_properties = _image_properties(physical_properties)
        relationship_id = media_relationships.get(block.id)
        if relationship_id is None:
            raise PresentationError(
                f"DOCX Media Block {block.id!r} has no package relationship"
            )
        return [
            _image_paragraph(
                block,
                relationship_id,
                usable_width,
                styles.style_for(block),
                paragraph_properties,
                image_properties,
                natural_size=(media_dimensions or {}).get(block.id),
                usable_height_emu=usable_height_emu,
            )
        ]
    raise PresentationError(f"unsupported DOCX content block: {block.kind}")


def _base_list_level(properties: dict[str, Any]) -> int:
    numbering = properties.get("numbering")
    if isinstance(numbering, dict) and "level" in numbering:
        level = numbering["level"]
        if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level <= 8:
            raise PresentationError("DOCX numbering level must be an integer between 0 and 8")
        return level
    return 0


def _split_list_item_level(item: str) -> tuple[int, str]:
    """Extract optional nested level encoded via leading spaces/tabs or '>' markers."""

    if item.startswith("\t"):
        level = len(item) - len(item.lstrip("\t"))
        return min(level, 4), item.lstrip("\t")
    if item.startswith("  "):
        spaces = len(item) - len(item.lstrip(" "))
        return min(spaces // 2, 4), item.lstrip(" ")
    if item.startswith("> "):
        level = 0
        rest = item
        while rest.startswith("> "):
            level += 1
            rest = rest[2:]
        return min(level, 4), rest
    return 0, item


def _list_level_paragraph_properties(
    base_props: dict[str, Any],
    level: int,
    *,
    has_numbering: bool,
) -> dict[str, Any]:
    if level <= 0 or has_numbering:
        return base_props
    cloned = dict(base_props)
    indentation = dict(cloned.get("indentation", {}))
    indentation["left"] = int(indentation.get("left", 0)) + level * 420
    cloned["indentation"] = indentation
    return cloned


def _block_section_spec(properties: dict[str, Any]) -> tuple[str, str] | None:
    section = properties.get("section")
    orientation = properties.get("orientation")
    page_size = properties.get("page_size")
    if section is not None:
        if not isinstance(section, dict):
            raise PresentationError("DOCX section property must be an object")
        unknown = set(section) - {"orientation", "page_size"}
        if unknown:
            raise PresentationError(
                f"unsupported DOCX section properties: {sorted(unknown)}"
            )
        orientation = section.get("orientation", orientation)
        page_size = section.get("page_size", page_size)
    if orientation is None and page_size is None:
        return None
    resolved_orientation = str(orientation or "portrait").strip().lower()
    if resolved_orientation not in {"portrait", "landscape"}:
        raise PresentationError(
            "DOCX section orientation must be 'portrait' or 'landscape'"
        )
    resolved_size = str(page_size or "A4").strip().upper()
    if resolved_size not in _PAGE_SIZES_TWIPS:
        raise PresentationError(
            f"DOCX section page_size must be one of {sorted(_PAGE_SIZES_TWIPS)}"
        )
    if resolved_orientation == "portrait" and page_size is None:
        return None
    return (resolved_orientation, resolved_size)


def _base_section_properties(body: etree._Element) -> etree._Element | None:
    sections = body.findall("./w:sectPr", NS)
    return sections[-1] if sections else None


def _make_section_properties(
    base_sect_pr: etree._Element,
    *,
    orientation: str,
    page_size: str,
) -> etree._Element:
    sect = copy.deepcopy(base_sect_pr)
    short_side, long_side = _PAGE_SIZES_TWIPS[page_size]
    pg_sz = sect.find("./w:pgSz", NS)
    if pg_sz is None:
        pg_sz = etree.SubElement(sect, w("pgSz"))
    if orientation == "landscape":
        pg_sz.set(w("w"), str(long_side))
        pg_sz.set(w("h"), str(short_side))
        pg_sz.set(w("orient"), "landscape")
    else:
        pg_sz.set(w("w"), str(short_side))
        pg_sz.set(w("h"), str(long_side))
        pg_sz.attrib.pop(w("orient"), None)
    return sect


def _section_break_paragraph(sect_pr: etree._Element) -> etree._Element:
    paragraph = etree.Element(w("p"))
    p_pr = etree.SubElement(paragraph, w("pPr"))
    p_pr.append(sect_pr)
    return paragraph


def _section_usable_dimensions(
    base_sect_pr: etree._Element,
    *,
    orientation: str,
    page_size: str,
) -> tuple[int, int]:
    short_side, long_side = _PAGE_SIZES_TWIPS[page_size]
    width = long_side if orientation == "landscape" else short_side
    height = short_side if orientation == "landscape" else long_side
    margins = base_sect_pr.find("./w:pgMar", NS)
    left = int(margins.get(w("left"), "1440")) if margins is not None else 1440
    right = int(margins.get(w("right"), "1440")) if margins is not None else 1440
    top = int(margins.get(w("top"), "1440")) if margins is not None else 1440
    bottom = int(margins.get(w("bottom"), "1440")) if margins is not None else 1440
    usable_w = max(3600, width - left - right - 240)
    usable_h_emu = max(3600, height - top - bottom) * 635
    return usable_w, usable_h_emu


def _usable_height_emu(body: etree._Element) -> int:
    sections = body.findall("./w:sectPr", NS)
    if not sections:
        return (16838 - 2880) * 635
    section = sections[-1]
    page_size = section.find("./w:pgSz", NS)
    margins = section.find("./w:pgMar", NS)
    if page_size is None or margins is None:
        return (16838 - 2880) * 635
    page_height = int(page_size.get(w("h"), "16838"))
    top = int(margins.get(w("top"), "1440"))
    bottom = int(margins.get(w("bottom"), "1440"))
    return max(3600, page_height - top - bottom) * 635


def _literal_list_marker(properties: dict[str, Any], *, ordered: bool) -> str:
    marker = properties.get("literal_marker")
    if marker is None:
        return ""
    expected = "decimal" if ordered else "bullet"
    if marker != expected:
        raise PresentationError(
            f"DOCX literal list marker must be {expected!r}, got {marker!r}"
        )
    return "decimal" if ordered else "•"

def _usable_width(body: etree._Element) -> int:
    sections = body.findall("./w:sectPr", NS)
    if not sections:
        return 9360
    section = sections[-1]
    page_size = section.find("./w:pgSz", NS)
    margins = section.find("./w:pgMar", NS)
    if page_size is None or margins is None:
        return 9360
    page_width = int(page_size.get(w("w"), "12240"))
    left = int(margins.get(w("left"), "1440"))
    right = int(margins.get(w("right"), "1440"))
    return page_width - left - right - 240
