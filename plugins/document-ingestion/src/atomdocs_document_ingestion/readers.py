"""Source-format readers shared by domain Connectors and document tooling.

Readers preserve source values. Business selection and normalization belong to
Domain Plugins; rows and paragraphs retain one-based source coordinates.
"""
from __future__ import annotations
import re
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET
from openpyxl import load_workbook
from pypdf import PdfReader

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
ORDERED_LIST_PREFIX = re.compile(r"^\s*(?:[（(]\s*(?P<parenthesized>\d+)\s*[）)]|(?P<plain>\d+)\s*[、.．)）])\s*")
UNORDERED_LIST_PREFIX = re.compile(r"^\s*[\u2022\u25aa\u25cf\u25e6\u25a0\u25a1\uf06c\uf0d8\uf0fc]\s*")

def _numbering_definitions(
    package: zipfile.ZipFile,
) -> dict[str, dict[int, tuple[str, int]]]:
    if "word/numbering.xml" not in package.namelist():
        return {}
    root = ET.fromstring(package.read("word/numbering.xml"))
    abstracts: dict[str, dict[int, tuple[str, int]]] = {}
    for abstract in root.findall(f"{{{W_NS}}}abstractNum"):
        abstract_id = abstract.get(f"{{{W_NS}}}abstractNumId", "")
        levels: dict[int, tuple[str, int]] = {}
        for level in abstract.findall(f"{{{W_NS}}}lvl"):
            level_index = int(level.get(f"{{{W_NS}}}ilvl", "0"))
            format_node = level.find(f"{{{W_NS}}}numFmt")
            start_node = level.find(f"{{{W_NS}}}start")
            number_format = (
                format_node.get(f"{{{W_NS}}}val", "decimal")
                if format_node is not None
                else "decimal"
            )
            start = (
                int(start_node.get(f"{{{W_NS}}}val", "1"))
                if start_node is not None
                else 1
            )
            levels[level_index] = (number_format, start)
        abstracts[abstract_id] = levels

    definitions: dict[str, dict[int, tuple[str, int]]] = {}
    for numbering in root.findall(f"{{{W_NS}}}num"):
        number_id = numbering.get(f"{{{W_NS}}}numId", "")
        abstract_node = numbering.find(f"{{{W_NS}}}abstractNumId")
        if abstract_node is None:
            continue
        abstract_id = abstract_node.get(f"{{{W_NS}}}val", "")
        levels = dict(abstracts.get(abstract_id, {}))
        for override in numbering.findall(f"{{{W_NS}}}lvlOverride"):
            level_index = int(override.get(f"{{{W_NS}}}ilvl", "0"))
            number_format, start = levels.get(level_index, ("decimal", 1))
            start_node = override.find(f"{{{W_NS}}}startOverride")
            level_node = override.find(f"{{{W_NS}}}lvl")
            if level_node is not None:
                format_node = level_node.find(f"{{{W_NS}}}numFmt")
                level_start_node = level_node.find(f"{{{W_NS}}}start")
                if format_node is not None:
                    number_format = format_node.get(
                        f"{{{W_NS}}}val",
                        number_format,
                    )
                if level_start_node is not None:
                    start = int(level_start_node.get(f"{{{W_NS}}}val", str(start)))
            if start_node is not None:
                start = int(start_node.get(f"{{{W_NS}}}val", str(start)))
            levels[level_index] = (number_format, start)
        definitions[number_id] = levels
    return definitions

def _list_identity(
    node: ET.Element,
    style_numbering: tuple[str | None, int] | None,
) -> tuple[str | None, int]:
    numbering = node.find(f"./{{{W_NS}}}pPr/{{{W_NS}}}numPr")
    if numbering is None:
        return style_numbering or (None, 0)
    number_node = numbering.find(f"{{{W_NS}}}numId")
    level_node = numbering.find(f"{{{W_NS}}}ilvl")
    number_id = (
        number_node.get(f"{{{W_NS}}}val")
        if number_node is not None
        else None
    )
    level = (
        int(level_node.get(f"{{{W_NS}}}val", "0"))
        if level_node is not None
        else 0
    )
    return number_id, level

def _normalize_list_item(
    text: str,
    *,
    number_format: str | None = None,
    ordinal: int | None = None,
) -> tuple[str, str, int | None]:
    ordered = ORDERED_LIST_PREFIX.match(text)
    if ordered:
        explicit = ordered.group("parenthesized") or ordered.group("plain")
        return (
            text[ordered.end() :].strip(),
            "ordered_list_item",
            int(explicit),
        )
    unordered = UNORDERED_LIST_PREFIX.match(text)
    if unordered:
        return text[unordered.end() :].strip(), "unordered_list_item", None
    if number_format not in {None, "none"}:
        if number_format == "bullet":
            return text.strip(), "unordered_list_item", None
        return text.strip(), "ordered_list_item", ordinal
    return text.strip(), "paragraph", None

def read_docx_paragraphs(path: Path) -> list[dict[str, Any]]:
    with zipfile.ZipFile(path) as package:
        numbering_definitions = _numbering_definitions(package)
        styles: dict[str, tuple[str, int, str | None, int]] = {}
        if "word/styles.xml" in package.namelist():
            root = ET.fromstring(package.read("word/styles.xml"))
            for style in root.findall(f".//{{{W_NS}}}style"):
                style_id = style.get(f"{{{W_NS}}}styleId", "")
                name_node = style.find(f"{{{W_NS}}}name")
                outline = style.find(f".//{{{W_NS}}}outlineLvl")
                name = (
                    name_node.get(f"{{{W_NS}}}val", "")
                    if name_node is not None
                    else ""
                )
                level = (
                    int(outline.get(f"{{{W_NS}}}val", "0")) + 1
                    if outline is not None
                    else 0
                )
                heading_match = re.search(r"(?:heading|标题)\s*([1-9])", name, re.I)
                if not level and heading_match:
                    level = int(heading_match.group(1))
                number_node = style.find(
                    f"./{{{W_NS}}}pPr/{{{W_NS}}}numPr/{{{W_NS}}}numId"
                )
                list_level_node = style.find(
                    f"./{{{W_NS}}}pPr/{{{W_NS}}}numPr/{{{W_NS}}}ilvl"
                )
                styles[style_id] = (
                    name,
                    level,
                    (
                        number_node.get(f"{{{W_NS}}}val")
                        if number_node is not None
                        else None
                    ),
                    (
                        int(list_level_node.get(f"{{{W_NS}}}val", "0"))
                        if list_level_node is not None
                        else 0
                    ),
                )

        root = ET.fromstring(package.read("word/document.xml"))
        paragraphs: list[dict[str, Any]] = []
        heading_path: list[str] = []
        numbering_counters: dict[tuple[str, int], int] = {}
        for index, node in enumerate(root.findall(f".//{{{W_NS}}}p"), start=1):
            text = "".join(
                item.text or "" for item in node.findall(f".//{{{W_NS}}}t")
            ).strip()
            if not text:
                continue
            style_node = node.find(f"./{{{W_NS}}}pPr/{{{W_NS}}}pStyle")
            style_id = (
                style_node.get(f"{{{W_NS}}}val", "")
                if style_node is not None
                else ""
            )
            style_name, level, style_number_id, style_list_level = styles.get(
                style_id,
                (style_id, 0, None, 0),
            )
            kind = "heading" if level else "paragraph"
            number_id, list_level = _list_identity(
                node,
                (
                    (style_number_id, style_list_level)
                    if style_number_id is not None
                    else None
                ),
            )
            is_table_of_contents = bool(
                re.match(r"^(?:toc\b|目录)", style_name, re.I)
            )
            if is_table_of_contents:
                number_id = None
            number_format: str | None = None
            ordinal: int | None = None
            if number_id not in {None, "0"}:
                number_format, start = numbering_definitions.get(
                    number_id,
                    {},
                ).get(list_level, ("decimal", 1))
                counter_key = (number_id, list_level)
                ordinal = numbering_counters.get(counter_key, start - 1) + 1
                numbering_counters[counter_key] = ordinal
                for key in tuple(numbering_counters):
                    if key[0] == number_id and key[1] > list_level:
                        del numbering_counters[key]
            if is_table_of_contents:
                normalized_text = text.strip()
                paragraph_kind = "paragraph"
                list_ordinal = None
            else:
                normalized_text, paragraph_kind, list_ordinal = _normalize_list_item(
                    text,
                    number_format=number_format,
                    ordinal=ordinal,
                )
            if level:
                heading_path = heading_path[: level - 1]
                heading_path.append(normalized_text)
            paragraphs.append(
                {
                    "index": index,
                    "text": normalized_text,
                    "kind": kind,
                    "paragraph_kind": (
                        "paragraph" if kind == "heading" else paragraph_kind
                    ),
                    "list_level": list_level if paragraph_kind != "paragraph" else None,
                    "list_ordinal": (
                        list_ordinal if paragraph_kind == "ordered_list_item" else None
                    ),
                    "level": level,
                    "style": style_name,
                    "heading_path": tuple(heading_path),
                }
            )
    return paragraphs

def read_docx_table_rows(path: Path) -> list[dict[str, Any]]:
    """Return DOCX table rows with stable table/row source locators."""
    with zipfile.ZipFile(path) as package:
        root = ET.fromstring(package.read("word/document.xml"))
    rows: list[dict[str, Any]] = []
    for table_index, table in enumerate(
        root.findall(f".//{{{W_NS}}}tbl"),
        start=1,
    ):
        for row_index, row in enumerate(
            table.findall(f"{{{W_NS}}}tr"),
            start=1,
        ):
            cells = tuple(
                "".join(
                    node.text or ""
                    for node in cell.findall(f".//{{{W_NS}}}t")
                ).strip()
                for cell in row.findall(f"{{{W_NS}}}tc")
            )
            rows.append({
                "cells": cells,
                "locator": f"table:{table_index}:row:{row_index}",
            })
    return rows


def read_xlsx_sheets(path: Path | str, *, data_only: bool = True) -> dict[str, list[list[Any]]]:
    """Read cached values or source formulas at physical row/column coordinates.

    Formula calculation belongs to the source producer. An absent cached value
    remains None and must be treated as unresolved by the domain contract.
    Set data_only=False to inspect formulas; this never evaluates the workbook.
    """
    book = load_workbook(Path(path), read_only=True, data_only=data_only)
    try:
        return {sheet.title: [list(row) for row in sheet.iter_rows(values_only=True)] for sheet in book.worksheets}
    finally:
        book.close()


def read_pdf_pages(path: Path | str) -> tuple[str, ...]:
    """Return page text in layout order; empty/image-only pages stay empty."""
    with Path(path).open("rb") as stream:
        reader = PdfReader(stream)
        return tuple(page.extract_text(extraction_mode="layout") or "" for page in reader.pages)


def read_xls_sheets(path: Path | str) -> dict[str, list[list[Any]]]:
    """Read legacy XLS cached values with the same physical coordinates as XLSX.

    Empty cells remain None; Excel errors remain error strings, never numbers.
    Dates use the workbook epoch and booleans preserve their type.
    """
    import xlrd

    with xlrd.open_workbook(str(path), on_demand=True) as book:
        def value(cell):
            if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                return None
            if cell.ctype == xlrd.XL_CELL_DATE:
                return xlrd.xldate_as_datetime(cell.value, book.datemode)
            if cell.ctype == xlrd.XL_CELL_BOOLEAN:
                return bool(cell.value)
            if cell.ctype == xlrd.XL_CELL_ERROR:
                return xlrd.error_text_from_code.get(cell.value, "#UNKNOWN!")
            return cell.value

        return {
            sheet.name: [[value(sheet.cell(row, column)) for column in range(sheet.ncols)]
                         for row in range(sheet.nrows)]
            for sheet in book.sheets()
        }
