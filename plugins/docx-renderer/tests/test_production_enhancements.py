"""Tests for production DOCX typography, layout, fields, and font subsetting."""

from __future__ import annotations

import io
from pathlib import Path
import zipfile

from lxml import etree
from PIL import Image
import pytest

from atomdocs import Block, PresentationError
from atomdocs_docx_renderer.fonts import (
    collect_ooxml_text,
    embed_fonts,
    resolve_embedded_fonts,
    subset_embedded_fonts,
)
from atomdocs_docx_renderer.ooxml import NS, StyleMap, _paragraph, replace_native_slots


def _base_document() -> bytes:
    return (
        b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b"<w:body>"
        b"<w:p><w:r><w:t>anchor</w:t></w:r></w:p>"
        b'<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        b'<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"/></w:sectPr>'
        b"</w:body></w:document>"
    )


def test_inline_rich_text_parses_styles_and_preserves_masked_stars() -> None:
    paragraph = _paragraph(
        "本工程**总投资**为*342.15*万元，采用`DCOOS`总线，占地120m^2^，减排CO~2~，脱敏110101********1234，系数 3 * 5。",
        "Normal",
    )
    assert paragraph.xpath(".//w:r[w:rPr/w:b]/w:t/text()", namespaces=NS) == ["总投资"]
    assert paragraph.xpath(".//w:r[w:rPr/w:i]/w:t/text()", namespaces=NS) == ["342.15"]
    assert paragraph.xpath(
        './/w:r[w:rPr/w:rFonts/@w:ascii="Courier New"]/w:t/text()', namespaces=NS
    ) == ["DCOOS"]
    assert paragraph.xpath(
        './/w:r[w:rPr/w:vertAlign/@w:val="superscript"]/w:t/text()', namespaces=NS
    ) == ["2"]
    assert paragraph.xpath(
        './/w:r[w:rPr/w:vertAlign/@w:val="subscript"]/w:t/text()', namespaces=NS
    ) == ["2"]
    full = "".join(paragraph.xpath(".//w:t/text()", namespaces=NS))
    assert "110101********1234" in full
    assert "3 * 5" in full


def test_code_blocks_do_not_parse_inline_markdown() -> None:
    blocks = (
        Block("code-1", "code-1", "code", None, 0, text="x = **keep** + `raw`"),
    )
    styles = StyleMap(blocks={"code-1": "Normal"}, fonts={}, native_styles={"normal": "Normal"})
    res = replace_native_slots(
        _base_document(),
        blocks,
        ({"mode": "range", "from_block": "code-1", "through_block": "code-1", "target_start": "a", "target_end": "a"},),
        {"a": "word/document.xml::/w:document/w:body/w:p[1]"},
        styles,
    )
    root = etree.fromstring(res)
    assert root.xpath(".//w:r[w:rPr/w:b]", namespaces=NS) == []
    assert "".join(root.xpath(".//w:t/text()", namespaces=NS)) == "x = **keep** + `raw`"


def test_image_preserves_natural_aspect_ratio_and_caps_height() -> None:
    blocks = (
        Block("portrait-img", "portrait-img", "media", None, 0, alt_text="竖版架构图", resource_id="r1"),
        Block("wide-img", "wide-img", "media", None, 1, alt_text="超宽拓扑图", resource_id="r2"),
    )
    styles = StyleMap(
        blocks={"portrait-img": "Normal", "wide-img": "Normal"},
        fonts={},
        native_styles={"normal": "Normal"},
    )
    res = replace_native_slots(
        _base_document(),
        blocks,
        ({"mode": "range", "from_block": "portrait-img", "through_block": "wide-img", "target_start": "a", "target_end": "a"},),
        {"a": "word/document.xml::/w:document/w:body/w:p[1]"},
        styles,
        media_relationships={"portrait-img": "rId10", "wide-img": "rId11"},
        media_dimensions={"portrait-img": (800, 1200), "wide-img": (2400, 1000)},
    )
    root = etree.fromstring(res)
    extents = root.xpath(".//*[local-name()='extent']")
    assert len(extents) == 2
    cx1, cy1 = int(extents[0].get("cx")), int(extents[0].get("cy"))
    cx2, cy2 = int(extents[1].get("cx")), int(extents[1].get("cy"))
    assert abs((cx1 / cy1) - (800 / 1200)) < 0.02
    assert abs((cx2 / cy2) - (2400 / 1000)) < 0.02


def test_seq_auto_number_and_forward_ref_cross_references() -> None:
    blocks = (
        Block("p1", "p1", "paragraph", None, 0, text="方案详见{{ref:fig-cap}}与{{ref:tbl-cap}}。"),
        Block("fig-cap", "fig-cap", "paragraph", None, 1, text="总体架构图"),
        Block("tbl-cap", "tbl-cap", "paragraph", None, 2, text="表 {{seq:表}} 投资估算总表"),
    )
    styles = StyleMap(blocks={b.id: "Normal" for b in blocks}, fonts={}, native_styles={"normal": "Normal"})
    res = replace_native_slots(
        _base_document(),
        blocks,
        ({"mode": "range", "from_block": "p1", "through_block": "tbl-cap", "target_start": "a", "target_end": "a"},),
        {"a": "word/document.xml::/w:document/w:body/w:p[1]"},
        styles,
        physical_properties={"fig-cap": {"auto_number": {"sequence": "图", "prefix": "图 "}}},
    )
    root = etree.fromstring(res)
    instrs = [node.text.strip() for node in root.xpath(".//w:instrText", namespaces=NS)]
    assert "REF _AtomRef_fig_cap \\h" in instrs
    assert "REF _AtomRef_tbl_cap \\h" in instrs
    assert "SEQ 图 \\* ARABIC" in instrs
    assert "SEQ 表 \\* ARABIC" in instrs
    bookmarks = set(root.xpath(".//w:bookmarkStart/@w:name", namespaces=NS))
    assert "_AtomRef_fig_cap" in bookmarks
    assert "_AtomRef_tbl_cap" in bookmarks


def test_landscape_section_switch_and_wide_table_columns() -> None:
    wide_rows = (
        tuple(f"列{i}" for i in range(14)),
        tuple(str(i * 10) for i in range(14)),
    )
    blocks = (
        Block("before", "before", "paragraph", None, 0, text="前置段落"),
        Block("wide", "wide", "table", None, 1, rows=wide_rows),
        Block("after", "after", "paragraph", None, 2, text="后置段落"),
    )
    styles = StyleMap(blocks={b.id: "Normal" for b in blocks}, fonts={}, native_styles={"normal": "Normal"})
    res = replace_native_slots(
        _base_document(),
        blocks,
        ({"mode": "range", "from_block": "before", "through_block": "after", "target_start": "a", "target_end": "a"},),
        {"a": "word/document.xml::/w:document/w:body/w:p[1]"},
        styles,
        physical_properties={"wide": {"cell_paragraph_style": "Normal", "orientation": "landscape"}},
    )
    root = etree.fromstring(res)
    landscape_pgsz = root.xpath('.//w:pPr/w:sectPr/w:pgSz[@w:orient="landscape"]', namespaces=NS)
    assert len(landscape_pgsz) == 1
    assert int(landscape_pgsz[0].get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}w")) == 16838
    tbl_width = int(root.xpath(".//w:tbl/w:tblPr/w:tblW/@w:w", namespaces=NS)[0])
    # Landscape usable width is substantially wider than portrait (~8786 dxa)
    assert tbl_width > 12000


def test_multilevel_list_sets_distinct_ilvl() -> None:
    blocks = (
        Block("lst", "lst", "unordered_list", None, 0, items=("一级条目", "  二级子条目", "    三级子条目")),
    )
    styles = StyleMap(blocks={"lst": "Normal"}, fonts={}, native_styles={"normal": "Normal"})
    res = replace_native_slots(
        _base_document(),
        blocks,
        ({"mode": "range", "from_block": "lst", "through_block": "lst", "target_start": "a", "target_end": "a"},),
        {"a": "word/document.xml::/w:document/w:body/w:p[1]"},
        styles,
        numbering_ids={"lst": 7},
    )
    root = etree.fromstring(res)
    ilvls = root.xpath(".//w:numPr/w:ilvl/@w:val", namespaces=NS)
    assert ilvls == ["0", "1", "2"]


def test_embedded_font_subsetting_is_deterministic_and_compact(tmp_path: Path) -> None:
    fonts = resolve_embedded_fonts(
        [{"family": "Noto Sans CJK SC", "style": "regular", "source": "builtin:noto-sans-cjk-sc-regular"}],
        tmp_path,
    )
    text = collect_ooxml_text(_base_document()) + "可行性研究报告投资估算总计架构设计"
    sub1 = subset_embedded_fonts(fonts, text)
    sub2 = subset_embedded_fonts(fonts, text)
    assert sub1[0].fingerprint == sub2[0].fingerprint
    assert sub1[0].subsetted is True
    assert len(sub1[0].payload) < len(fonts[0].payload) * 0.05

    font_table = b'<w:fonts xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>'
    content_types = b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>'
    update = embed_fonts(font_table, None, content_types, sub1, set())
    ft_root = etree.fromstring(update.font_table)
    assert ft_root.xpath(".//w:embedRegular/@w:subsetted", namespaces=NS) == ["1"]
