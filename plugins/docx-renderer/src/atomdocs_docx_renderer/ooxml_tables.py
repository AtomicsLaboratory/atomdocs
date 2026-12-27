"""Construct and validate fixed-layout DOCX tables."""

from __future__ import annotations

import re
from typing import Any

from lxml import etree

from atomdocs import PresentationError
from atomdocs_docx_renderer.ooxml_inline import InlineContext
from atomdocs_docx_renderer.ooxml_namespaces import w
from atomdocs_docx_renderer.ooxml_paragraphs import _paragraph
from atomdocs_docx_renderer.ooxml_styles import StyleMap

def _table(
    rows: tuple[tuple[str, ...], ...],
    styles: StyleMap,
    usable_width: int,
    table_style: str,
    physical_properties: dict[str, Any],
    *,
    inline_context: InlineContext | None = None,
) -> etree._Element:
    if not rows or not rows[0]:
        raise PresentationError("Content table must not be empty")
    column_count = len(rows[0])
    if any(len(row) != column_count for row in rows):
        raise PresentationError("Content table rows must have equal column counts")
    settings = _table_properties(
        physical_properties,
        row_count=len(rows),
        column_count=column_count,
    )
    cell_paragraph_style = styles.native_style(
        settings["cell_paragraph_style"]
    )
    widths = _column_widths(
        rows,
        usable_width,
        settings["column_widths"],
    )
    table = etree.Element(w("tbl"))
    properties = etree.SubElement(table, w("tblPr"))
    style = etree.SubElement(properties, w("tblStyle"))
    style.set(w("val"), table_style)
    table_width = etree.SubElement(properties, w("tblW"))
    table_width.set(w("w"), str(sum(widths)))
    table_width.set(w("type"), "dxa")
    indent = etree.SubElement(properties, w("tblInd"))
    indent.set(w("w"), str(settings["table_indent"]))
    indent.set(w("type"), "dxa")
    layout = etree.SubElement(properties, w("tblLayout"))
    layout.set(w("type"), "fixed")
    cell_margins = etree.SubElement(properties, w("tblCellMar"))
    for edge, value in settings["cell_margins"].items():
        margin = etree.SubElement(cell_margins, w(edge))
        margin.set(w("w"), str(value))
        margin.set(w("type"), "dxa")

    grid = etree.SubElement(table, w("tblGrid"))
    for width in widths:
        column = etree.SubElement(grid, w("gridCol"))
        column.set(w("w"), str(width))

    centered_columns = _centered_columns(rows)
    merge_starts, vertical_continuations, covered = _table_merges(
        settings["merges"],
        len(rows),
        column_count,
    )
    for row_index, values in enumerate(rows):
        row = etree.SubElement(table, w("tr"))
        row_properties = etree.SubElement(row, w("trPr"))
        etree.SubElement(row_properties, w("cantSplit"))
        if row_index < settings["header_rows"]:
            etree.SubElement(row_properties, w("tblHeader"))
        column_index = 0
        while column_index < column_count:
            continuation = vertical_continuations.get((row_index, column_index))
            if continuation is not None:
                _, _, row_span, column_span = continuation
                cell = etree.SubElement(row, w("tc"))
                cell_properties = etree.SubElement(cell, w("tcPr"))
                _table_cell_properties(
                    cell_properties,
                    sum(widths[column_index : column_index + column_span]),
                    settings,
                    column_span=column_span,
                    vertical_merge="continue",
                    header=row_index < settings["header_rows"],
                )
                cell.append(
                    _paragraph(
                        "",
                        cell_paragraph_style,
                        font_size=settings["font_size"],
                        compact=True,
                    )
                )
                column_index += column_span
                continue
            if (row_index, column_index) in covered:
                column_index += 1
                continue
            merge = merge_starts.get((row_index, column_index))
            row_span, column_span = (
                (merge[2], merge[3]) if merge is not None else (1, 1)
            )
            value = values[column_index]
            cell = etree.SubElement(row, w("tc"))
            cell_properties = etree.SubElement(cell, w("tcPr"))
            _table_cell_properties(
                cell_properties,
                sum(widths[column_index : column_index + column_span]),
                settings,
                column_span=column_span,
                vertical_merge="restart" if row_span > 1 else None,
                header=row_index < settings["header_rows"],
            )
            alignment = settings["column_alignments"][column_index]
            if row_index < settings["header_rows"] or (
                alignment == "auto" and column_index in centered_columns
            ):
                alignment = "center"
            cell.append(
                _paragraph(
                    value,
                    cell_paragraph_style,
                    paragraph_properties={"alignment": alignment} if alignment != "auto" else None,
                    bold=row_index < settings["header_rows"],
                    font_size=settings["font_size"],
                    compact=True,
                    inline_context=inline_context,
                )
            )
            column_index += column_span
    return table


def _column_widths(
    rows: tuple[tuple[str, ...], ...],
    usable_width: int,
    configured: tuple[float, ...] | None = None,
) -> tuple[int, ...]:
    if configured is not None:
        total = sum(configured)
        widths = [
            max(360, round(usable_width * value / total))
            for value in configured
        ]
        widths[-1] += usable_width - sum(widths)
        return tuple(widths)
    col_count = len(rows[0])
    min_col_width = 720 if col_count * 720 <= usable_width else 360
    if col_count * min_col_width > usable_width:
        raise PresentationError(
            "DOCX table has too many columns for the template page width"
        )
    weights = [
        max(3, min(40, max(_display_width(row[index]) for row in rows)))
        for index in range(col_count)
    ]
    total_weight = sum(weights)
    widths = [max(min_col_width, usable_width * weight // total_weight) for weight in weights]
    difference = usable_width - sum(widths)
    if difference < 0:
        excess = -difference
        while excess > 0:
            widest_idx = max(range(col_count), key=lambda i: widths[i])
            reducible = widths[widest_idx] - min_col_width
            if reducible <= 0:
                raise PresentationError(
                    "DOCX table has too many columns for the template page width"
                )
            take = min(excess, reducible)
            widths[widest_idx] -= take
            excess -= take
    elif difference > 0:
        widths[-1] += difference
    return tuple(widths)


def _table_properties(
    properties: dict[str, Any],
    *,
    row_count: int,
    column_count: int,
) -> dict[str, Any]:
    unknown = set(properties) - {
        "header_rows",
        "column_widths",
        "column_alignments",
        "header_fill",
        "table_indent",
        "cell_margins",
        "merges",
        "font_size",
        "numbering",
        "cell_paragraph_style",
        "orientation",
        "page_size",
        "section",
    }
    if unknown:
        raise PresentationError(
            f"unknown DOCX table Physical Style properties: {sorted(unknown)}"
        )
    header_rows = properties.get("header_rows", 1)
    if not isinstance(header_rows, int) or not 0 <= header_rows <= row_count:
        raise PresentationError(
            "DOCX table header_rows must be between zero and the row count"
        )
    configured_widths = properties.get("column_widths")
    if configured_widths is not None:
        if (
            not isinstance(configured_widths, (list, tuple))
            or len(configured_widths) != column_count
            or any(
                not isinstance(item, (int, float)) or item <= 0
                for item in configured_widths
            )
        ):
            raise PresentationError(
                "DOCX table column_widths must contain one positive number per column"
            )
        configured_widths = tuple(float(item) for item in configured_widths)
    alignments = properties.get("column_alignments", ("auto",) * column_count)
    if (
        not isinstance(alignments, (list, tuple))
        or len(alignments) != column_count
        or any(item not in {"auto", "left", "center", "right"} for item in alignments)
    ):
        raise PresentationError(
            "DOCX table column_alignments must contain auto/left/center/right "
            "for every column"
        )
    header_fill = properties.get("header_fill", "F2F4F7")
    if not isinstance(header_fill, str) or not re.fullmatch(
        r"[0-9A-Fa-f]{6}", header_fill
    ):
        raise PresentationError("DOCX table header_fill must be a six-digit RGB value")
    table_indent = properties.get("table_indent", 120)
    if not isinstance(table_indent, int) or table_indent < 0:
        raise PresentationError("DOCX table table_indent must be a non-negative integer")
    margins = properties.get(
        "cell_margins",
        {"top": 80, "left": 120, "bottom": 80, "right": 120},
    )
    if (
        not isinstance(margins, dict)
        or set(margins) != {"top", "left", "bottom", "right"}
        or any(not isinstance(item, int) or item < 0 for item in margins.values())
    ):
        raise PresentationError(
            "DOCX table cell_margins must define non-negative top/left/bottom/right"
        )
    merges = properties.get("merges", ())
    if not isinstance(merges, (list, tuple)):
        raise PresentationError("DOCX table merges must be a list")
    font_size = properties.get("font_size")
    if font_size is not None and (
        not isinstance(font_size, (int, float))
        or not 6 <= font_size <= 72
    ):
        raise PresentationError("DOCX table font_size must be between 6 and 72 points")
    cell_paragraph_style = properties.get("cell_paragraph_style")
    if not isinstance(cell_paragraph_style, str) or not cell_paragraph_style.strip():
        raise PresentationError(
            "DOCX table registered Style must declare cell_paragraph_style"
        )
    return {
        "header_rows": header_rows,
        "column_widths": configured_widths,
        "column_alignments": tuple(alignments),
        "header_fill": header_fill.upper(),
        "table_indent": table_indent,
        "cell_margins": dict(margins),
        "merges": tuple(merges),
        "font_size": None if font_size is None else float(font_size),
        "cell_paragraph_style": cell_paragraph_style,
    }


def _table_merges(
    merges: tuple[Any, ...],
    row_count: int,
    column_count: int,
) -> tuple[
    dict[tuple[int, int], tuple[int, int, int, int]],
    dict[tuple[int, int], tuple[int, int, int, int]],
    set[tuple[int, int]],
]:
    starts: dict[tuple[int, int], tuple[int, int, int, int]] = {}
    continuations: dict[tuple[int, int], tuple[int, int, int, int]] = {}
    covered: set[tuple[int, int]] = set()
    occupied: set[tuple[int, int]] = set()
    for item in merges:
        if not isinstance(item, dict):
            raise PresentationError("each DOCX table merge must be an object")
        unknown = set(item) - {"row", "column", "row_span", "column_span"}
        if unknown:
            raise PresentationError(
                f"unknown DOCX table merge properties: {sorted(unknown)}"
            )
        values = (
            item.get("row"),
            item.get("column"),
            item.get("row_span", 1),
            item.get("column_span", 1),
        )
        if any(not isinstance(value, int) for value in values):
            raise PresentationError("DOCX table merge coordinates must be integers")
        row, column, row_span, column_span = values
        if (
            row < 0
            or column < 0
            or row_span < 1
            or column_span < 1
            or row + row_span > row_count
            or column + column_span > column_count
            or (row_span == 1 and column_span == 1)
        ):
            raise PresentationError("DOCX table merge is out of bounds or has no span")
        cells = {
            (current_row, current_column)
            for current_row in range(row, row + row_span)
            for current_column in range(column, column + column_span)
        }
        if occupied & cells:
            raise PresentationError("DOCX table merges overlap")
        occupied.update(cells)
        merge = (row, column, row_span, column_span)
        starts[(row, column)] = merge
        for current_row in range(row, row + row_span):
            if current_row > row:
                continuations[(current_row, column)] = merge
            for current_column in range(column, column + column_span):
                if (current_row, current_column) != (row, column):
                    covered.add((current_row, current_column))
    return starts, continuations, covered


def _table_cell_properties(
    properties: etree._Element,
    width: int,
    settings: dict[str, Any],
    *,
    column_span: int,
    vertical_merge: str | None,
    header: bool,
) -> None:
    cell_width = etree.SubElement(properties, w("tcW"))
    cell_width.set(w("w"), str(width))
    cell_width.set(w("type"), "dxa")
    if column_span > 1:
        span = etree.SubElement(properties, w("gridSpan"))
        span.set(w("val"), str(column_span))
    if vertical_merge is not None:
        merge = etree.SubElement(properties, w("vMerge"))
        if vertical_merge == "restart":
            merge.set(w("val"), "restart")
    margins = etree.SubElement(properties, w("tcMar"))
    for edge, margin_width in settings["cell_margins"].items():
        margin = etree.SubElement(margins, w(edge))
        margin.set(w("w"), str(margin_width))
        margin.set(w("type"), "dxa")
    if header:
        shading = etree.SubElement(properties, w("shd"))
        shading.set(w("fill"), settings["header_fill"])
    vertical = etree.SubElement(properties, w("vAlign"))
    vertical.set(w("val"), "center")


def _centered_columns(rows: tuple[tuple[str, ...], ...]) -> set[int]:
    result: set[int] = set()
    for index in range(len(rows[0])):
        values = [row[index].strip() for row in rows[1:]]
        if values and all(
            len(value) <= 12 or _looks_numeric(value) for value in values
        ):
            result.add(index)
    return result


def _looks_numeric(value: str) -> bool:
    return bool(re.fullmatch(r"[\d\s,./%+\-万元人天]+", value))


def _display_width(value: str) -> int:
    return sum(2 if ord(character) > 127 else 1 for character in value)
