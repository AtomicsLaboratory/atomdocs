"""Construct and validate DOCX paragraphs, runs, and images."""

from __future__ import annotations

from typing import Any

from lxml import etree

from atomdocs import Block, PresentationError
from atomdocs_docx_renderer.ooxml_inline import (
    InlineContext,
    append_bookmark_end,
    append_bookmark_start,
    append_field,
    append_run,
    tokenize_inline,
)
from atomdocs_docx_renderer.ooxml_namespaces import (
    A_NS,
    PIC_NS,
    R_NS,
    WP_NS,
    XML_NS,
    q,
    w,
)

def _image_paragraph(
    block: Block,
    relationship_id: str,
    usable_width: int,
    paragraph_style: str,
    paragraph_properties: dict[str, Any],
    image_properties: dict[str, Any],
    *,
    natural_size: tuple[int, int] | None = None,
    usable_height_emu: int | None = None,
) -> etree._Element:
    usable_width_emu = usable_width * 635
    max_width_inches = image_properties.get("max_width_inches")
    max_height_inches = image_properties.get("max_height_inches")
    effective_max_width = (
        min(usable_width_emu, round(max_width_inches * 914400))
        if max_width_inches is not None
        else usable_width_emu
    )
    effective_max_height = (
        round(max_height_inches * 914400)
        if max_height_inches is not None
        else (round(usable_height_emu * 0.78) if usable_height_emu else None)
    )
    configured_width = image_properties.get("width_inches")
    configured_height = image_properties.get("height_inches")
    if configured_width is not None and configured_height is not None:
        width = round(configured_width * 914400)
        height = round(configured_height * 914400)
    elif configured_width is not None:
        width = round(configured_width * 914400)
        if natural_size and natural_size[0] > 0 and natural_size[1] > 0:
            height = round(width * natural_size[1] / natural_size[0])
        else:
            height = width * 9 // 16
    elif natural_size and natural_size[0] > 0 and natural_size[1] > 0:
        px_w, px_h = natural_size
        # Target clean full-column fit without upscaling tiny icons excessively
        # Assume 150 DPI baseline for natural print sizing, capped by usable width.
        natural_width_emu = round((px_w / 150.0) * 914400)
        width = min(effective_max_width, max(natural_width_emu, round(effective_max_width * 0.85)))
        if px_w < 480:
            width = min(effective_max_width, round((px_w / 96.0) * 914400))
        height = round(width * px_h / px_w)
    else:
        width = min(effective_max_width, 6 * 914400)
        height = width * 9 // 16

    if width > effective_max_width and width > 0:
        height = round(height * effective_max_width / width)
        width = effective_max_width
    if effective_max_height is not None and height > effective_max_height and height > 0:
        width = round(width * effective_max_height / height)
        height = effective_max_height
    paragraph = etree.Element(w("p"))
    properties = etree.SubElement(paragraph, w("pPr"))
    style = etree.SubElement(properties, w("pStyle"))
    style.set(w("val"), paragraph_style)
    _append_paragraph_properties(properties, paragraph_properties)
    run = etree.SubElement(paragraph, w("r"))
    drawing = etree.SubElement(run, w("drawing"))
    inline = etree.SubElement(drawing, q(WP_NS, "inline"))
    for name in ("distT", "distB", "distL", "distR"):
        inline.set(name, "0")
    extent = etree.SubElement(inline, q(WP_NS, "extent"))
    extent.set("cx", str(width))
    extent.set("cy", str(height))
    effect = etree.SubElement(inline, q(WP_NS, "effectExtent"))
    for name in ("l", "t", "r", "b"):
        effect.set(name, "0")
    properties_node = etree.SubElement(inline, q(WP_NS, "docPr"))
    properties_node.set("id", str(block.order + 1000))
    properties_node.set("name", block.id)
    properties_node.set("descr", block.alt_text)
    frame = etree.SubElement(inline, q(WP_NS, "cNvGraphicFramePr"))
    locks = etree.SubElement(frame, q(A_NS, "graphicFrameLocks"))
    locks.set("noChangeAspect", "1")
    graphic = etree.SubElement(inline, q(A_NS, "graphic"))
    graphic_data = etree.SubElement(graphic, q(A_NS, "graphicData"))
    graphic_data.set("uri", PIC_NS)
    picture = etree.SubElement(graphic_data, q(PIC_NS, "pic"))
    non_visual = etree.SubElement(picture, q(PIC_NS, "nvPicPr"))
    picture_properties = etree.SubElement(non_visual, q(PIC_NS, "cNvPr"))
    picture_properties.set("id", "0")
    picture_properties.set("name", block.id)
    picture_properties.set("descr", block.alt_text)
    etree.SubElement(non_visual, q(PIC_NS, "cNvPicPr"))
    fill = etree.SubElement(picture, q(PIC_NS, "blipFill"))
    blip = etree.SubElement(fill, q(A_NS, "blip"))
    blip.set(q(R_NS, "embed"), relationship_id)
    stretch = etree.SubElement(fill, q(A_NS, "stretch"))
    etree.SubElement(stretch, q(A_NS, "fillRect"))
    shape = etree.SubElement(picture, q(PIC_NS, "spPr"))
    transform = etree.SubElement(shape, q(A_NS, "xfrm"))
    offset = etree.SubElement(transform, q(A_NS, "off"))
    offset.set("x", "0")
    offset.set("y", "0")
    shape_extent = etree.SubElement(transform, q(A_NS, "ext"))
    shape_extent.set("cx", str(width))
    shape_extent.set("cy", str(height))
    geometry = etree.SubElement(shape, q(A_NS, "prstGeom"))
    geometry.set("prst", "rect")
    etree.SubElement(geometry, q(A_NS, "avLst"))
    return paragraph

def _paragraph(
    text: str,
    style_id: str,
    *,
    font: str = "",
    centered: bool = False,
    bold: bool = False,
    numbering_id: int | None = None,
    numbering_level: int = 0,
    font_size: float | None = None,
    compact: bool = False,
    paragraph_properties: dict[str, Any] | None = None,
    parse_inline: bool = True,
    inline_context: InlineContext | None = None,
    bookmark_name: str | None = None,
    auto_number: dict[str, Any] | None = None,
) -> etree._Element:
    paragraph = etree.Element(w("p"))
    properties = etree.SubElement(paragraph, w("pPr"))
    style = etree.SubElement(properties, w("pStyle"))
    style.set(w("val"), style_id)
    if numbering_id is not None:
        numbering = etree.SubElement(properties, w("numPr"))
        level = etree.SubElement(numbering, w("ilvl"))
        level.set(w("val"), str(max(0, min(8, numbering_level))))
        number = etree.SubElement(numbering, w("numId"))
        number.set(w("val"), str(numbering_id))
    if compact:
        paragraph_properties = {
            "spacing": {"before": 0, "after": 0, "line": 240, "line_rule": "auto"},
            "indentation": {"left": 0, "right": 0, "first_line": 0, "first_line_chars": 0},
            **(paragraph_properties or {}),
        }
    _append_paragraph_properties(properties, paragraph_properties or {})
    if centered:
        alignment = etree.SubElement(properties, w("jc"))
        alignment.set(w("val"), "center")

    ctx = inline_context or InlineContext()
    bm_id: int | None = None
    if bookmark_name:
        bm_id = ctx.allocate_bookmark_id()
        append_bookmark_start(paragraph, bm_id, bookmark_name)

    if auto_number and auto_number.get("sequence"):
        seq_name = str(auto_number["sequence"]).strip()
        prefix = str(auto_number.get("prefix", f"{seq_name} "))
        separator = str(auto_number.get("separator", " "))
        seq_val = str(ctx.next_seq(seq_name))
        if prefix:
            append_run(paragraph, prefix, font=font, bold=bold, font_size=font_size)
        append_field(
            paragraph,
            f"SEQ {seq_name} \\* ARABIC",
            seq_val,
            font=font,
            bold=bold,
            font_size=font_size,
        )
        if bm_id is not None:
            append_bookmark_end(paragraph, bm_id)
            bm_id = None
        if separator and text:
            append_run(paragraph, separator, font=font, bold=bold, font_size=font_size)

    if not parse_inline:
        append_run(paragraph, text, font=font, bold=bold, font_size=font_size)
    else:
        tokens = tokenize_inline(text)
        for token in tokens:
            if token.kind == "seq":
                seq_val = str(ctx.next_seq(token.field_target))
                append_field(
                    paragraph,
                    f"SEQ {token.field_target} \\* ARABIC",
                    seq_val,
                    font=font,
                    bold=bold,
                    font_size=font_size,
                )
            elif token.kind == "ref":
                target_bm = ctx.bookmark_for(token.field_target)
                cached = ctx.ref_labels.get(token.field_target, token.field_target)
                append_field(
                    paragraph,
                    f"REF {target_bm} \\h",
                    cached,
                    font=font,
                    bold=bold,
                    font_size=font_size,
                )
            else:
                run_font = "Courier New" if token.code else font
                append_run(
                    paragraph,
                    token.text,
                    font=run_font,
                    bold=bold or token.bold,
                    italic=token.italic,
                    font_size=font_size,
                    vert_align=token.vert_align,
                )

    if bm_id is not None:
        append_bookmark_end(paragraph, bm_id)
    return paragraph


def _paragraph_properties(
    properties: dict[str, Any],
    *,
    allowed_root_keys: set[str],
    block_kind: str,
) -> dict[str, Any]:
    unknown_root = set(properties) - allowed_root_keys
    if unknown_root:
        raise PresentationError(
            f"unsupported DOCX {block_kind} Physical Style properties: "
            f"{sorted(unknown_root)}"
        )
    raw = properties.get("paragraph", {})
    if not isinstance(raw, dict):
        raise PresentationError(
            f"DOCX {block_kind} paragraph properties must be an object"
        )
    allowed = {
        "alignment",
        "keep_next",
        "keep_lines",
        "page_break_before",
        "widow_control",
        "spacing",
        "indentation",
    }
    unknown = set(raw) - allowed
    if unknown:
        raise PresentationError(
            f"unsupported DOCX paragraph properties: {sorted(unknown)}"
        )
    result = dict(raw)
    for key in (
        "keep_next",
        "keep_lines",
        "page_break_before",
        "widow_control",
    ):
        if key in result and not isinstance(result[key], bool):
            raise PresentationError(f"DOCX paragraph {key} must be a boolean")
    alignment = result.get("alignment")
    if alignment is not None and alignment not in {
        "left",
        "right",
        "center",
        "both",
        "distribute",
    }:
        raise PresentationError(
            "DOCX paragraph alignment must be left, right, center, both, "
            "or distribute"
        )
    result["spacing"] = _integer_properties(
        result.get("spacing", {}),
        label="paragraph spacing",
        allowed={"before", "after", "line"},
        extra_allowed={"line_rule"},
    )
    if "line_rule" in result["spacing"] and result["spacing"]["line_rule"] not in {
        "auto",
        "exact",
        "atLeast",
    }:
        raise PresentationError(
            "DOCX paragraph spacing line_rule must be auto, exact, or atLeast"
        )
    result["indentation"] = _integer_properties(
        result.get("indentation", {}),
        label="paragraph indentation",
        allowed={
            "left",
            "right",
            "first_line",
            "hanging",
            "first_line_chars",
            "hanging_chars",
        },
    )
    indentation = result["indentation"]
    if "first_line" in indentation and "hanging" in indentation:
        raise PresentationError(
            "DOCX paragraph indentation cannot set both first_line and hanging"
        )
    if "first_line_chars" in indentation and "hanging_chars" in indentation:
        raise PresentationError(
            "DOCX paragraph indentation cannot set both first_line_chars "
            "and hanging_chars"
        )
    return result


def _integer_properties(
    value: Any,
    *,
    label: str,
    allowed: set[str],
    extra_allowed: set[str] | None = None,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PresentationError(f"DOCX {label} must be an object")
    unknown = set(value) - allowed - (extra_allowed or set())
    if unknown:
        raise PresentationError(f"unsupported DOCX {label}: {sorted(unknown)}")
    for key in allowed & set(value):
        item = value[key]
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            raise PresentationError(
                f"DOCX {label} {key} must be a non-negative integer"
            )
    return dict(value)


def _append_paragraph_properties(
    properties: etree._Element,
    settings: dict[str, Any],
) -> None:
    boolean_elements = {
        "keep_next": "keepNext",
        "keep_lines": "keepLines",
        "page_break_before": "pageBreakBefore",
        "widow_control": "widowControl",
    }
    for key, tag in boolean_elements.items():
        if key not in settings:
            continue
        node = etree.Element(w(tag))
        if not settings[key]:
            node.set(w("val"), "0")
        _insert_paragraph_property(properties, node)
    spacing_settings = settings.get("spacing", {})
    if spacing_settings:
        spacing = etree.Element(w("spacing"))
        spacing_names = {
            "before": "before",
            "after": "after",
            "line": "line",
            "line_rule": "lineRule",
        }
        for key, attribute in spacing_names.items():
            if key in spacing_settings:
                spacing.set(w(attribute), str(spacing_settings[key]))
        _insert_paragraph_property(properties, spacing)
    indentation_settings = settings.get("indentation", {})
    if indentation_settings:
        indentation = etree.Element(w("ind"))
        indentation_names = {
            "left": "left",
            "right": "right",
            "first_line": "firstLine",
            "hanging": "hanging",
            "first_line_chars": "firstLineChars",
            "hanging_chars": "hangingChars",
        }
        for key, attribute in indentation_names.items():
            if key in indentation_settings:
                indentation.set(w(attribute), str(indentation_settings[key]))
        _insert_paragraph_property(properties, indentation)
    if alignment := settings.get("alignment"):
        node = etree.Element(w("jc"))
        node.set(w("val"), alignment)
        _insert_paragraph_property(properties, node)


def _insert_paragraph_property(
    properties: etree._Element,
    node: etree._Element,
) -> None:
    order = {
        w("pStyle"): 0,
        w("keepNext"): 1,
        w("keepLines"): 2,
        w("pageBreakBefore"): 3,
        w("widowControl"): 4,
        w("numPr"): 5,
        w("spacing"): 6,
        w("ind"): 7,
        w("jc"): 8,
        w("rPr"): 100,
    }
    rank = order.get(node.tag, 99)
    for index, child in enumerate(properties):
        if order.get(child.tag, 99) > rank:
            properties.insert(index, node)
            return
    properties.append(node)


def _image_properties(properties: dict[str, Any]) -> dict[str, Any]:
    raw = properties.get("image", {})
    if not isinstance(raw, dict):
        raise PresentationError("DOCX image properties must be an object")
    unknown = set(raw) - {
        "width_inches",
        "height_inches",
        "max_width_inches",
        "max_height_inches",
    }
    if unknown:
        raise PresentationError(
            f"unsupported DOCX image properties: {sorted(unknown)}"
        )
    width = raw.get("width_inches")
    height = raw.get("height_inches")
    max_width = raw.get("max_width_inches")
    max_height = raw.get("max_height_inches")
    if height is not None and width is None:
        raise PresentationError(
            "DOCX image height_inches requires width_inches"
        )
    for key, value in (
        ("width_inches", width),
        ("height_inches", height),
        ("max_width_inches", max_width),
        ("max_height_inches", max_height),
    ):
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or value <= 0
        ):
            raise PresentationError(f"DOCX image {key} must be a positive number")
    return dict(raw)
