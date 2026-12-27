"""Inline rich-text parsing, Word SEQ/REF fields, and bookmark tracking."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from lxml import etree

from atomdocs import Block
from atomdocs_docx_renderer.ooxml_namespaces import XML_NS, w


# Strict inline token matcher:
# - {{seq:图}} or {{seq:表}} -> native Word SEQ field
# - {{ref:block-id}} -> native Word REF cross-reference field
# - **bold** -> bold run (avoid matching masking stars like ****)
# - *italic* -> italic run (non-space boundaries, avoid multiplication like a * b)
# - `code` -> monospace inline run
# - ^sup^ -> superscript (short non-space tokens like m^2^, 10^6^)
# - ~sub~ -> subscript (short non-space tokens like CO~2~, H~2~O)
_INLINE_TOKEN = re.compile(
    r"(?P<seq>\{\{\s*seq:(?P<seq_name>[^}\s][^}]*?)\s*\}\})"
    r"|(?P<ref>\{\{\s*ref:(?P<ref_id>[A-Za-z0-9_.-]+)\s*\}\})"
    r"|(?<!\*)\*\*(?![*\s])(?P<bold>(?:(?!\*\*).)+?)(?<![*\s])\*\*(?!\*)"
    r"|(?<!\*)\*(?![*\s])(?P<italic>[^*\n]+?)(?<![*\s])\*(?!\*)"
    r"|`(?P<code>[^`\n]+?)`"
    r"|\^(?P<sup>[^\s^]{1,16})\^"
    r"|(?<!~)~(?P<sub>[^\s~]{1,16})~(?!~)"
)


@dataclass(frozen=True, slots=True)
class InlineToken:
    kind: str  # text | seq | ref
    text: str = ""
    bold: bool = False
    italic: bool = False
    code: bool = False
    vert_align: str = ""  # "" | "superscript" | "subscript"
    field_target: str = ""


@dataclass
class InlineContext:
    """Document-level sequence counters and cross-reference registry."""

    ref_labels: dict[str, str] = field(default_factory=dict)
    ref_bookmarks: dict[str, str] = field(default_factory=dict)
    seq_counters: dict[str, int] = field(default_factory=dict)
    next_bookmark_id: int = 100

    def next_seq(self, name: str) -> int:
        key = name.strip()
        value = self.seq_counters.get(key, 0) + 1
        self.seq_counters[key] = value
        return value

    def allocate_bookmark_id(self) -> int:
        current = self.next_bookmark_id
        self.next_bookmark_id += 1
        return current

    def bookmark_for(self, block_id: str) -> str:
        if block_id not in self.ref_bookmarks:
            safe = re.sub(r"[^A-Za-z0-9_]", "_", block_id)
            self.ref_bookmarks[block_id] = f"_AtomRef_{safe}"[:40]
        return self.ref_bookmarks[block_id]


def build_inline_context(
    blocks: tuple[Block, ...],
    physical_properties: dict[str, dict[str, Any]] | None = None,
) -> InlineContext:
    """Pre-scan all blocks to precompute SEQ numbers and REF display labels."""

    ctx = InlineContext()
    props_by_id = physical_properties or {}
    scan_counts: dict[str, int] = {}

    for block in blocks:
        block_props = props_by_id.get(block.id, {})
        auto_num = block_props.get("auto_number")
        if isinstance(auto_num, dict) and auto_num.get("sequence"):
            seq_name = str(auto_num["sequence"]).strip()
            prefix = str(auto_num.get("prefix", f"{seq_name} "))
            scan_counts[seq_name] = scan_counts.get(seq_name, 0) + 1
            number = scan_counts[seq_name]
            label = f"{prefix}{number}".strip()
            ctx.ref_labels[block.id] = label
            ctx.bookmark_for(block.id)

        texts: list[str] = []
        if block.kind in {"heading", "paragraph"}:
            texts.append(block.text)
        elif block.kind in {"ordered_list", "unordered_list"}:
            texts.extend(block.items)
        elif block.kind == "table":
            for row in block.rows:
                texts.extend(row)

        block_seq_label: str | None = None
        for text in texts:
            for match in _INLINE_TOKEN.finditer(text):
                seq_name = match.group("seq_name")
                if seq_name:
                    key = seq_name.strip()
                    scan_counts[key] = scan_counts.get(key, 0) + 1
                    number = scan_counts[key]
                    if block_seq_label is None:
                        block_seq_label = f"{key} {number}"
        if block_seq_label is not None and block.id not in ctx.ref_labels:
            ctx.ref_labels[block.id] = block_seq_label
            ctx.bookmark_for(block.id)
        elif block.kind == "heading" and block.id not in ctx.ref_labels:
            ctx.ref_labels[block.id] = block.text.strip()
            ctx.bookmark_for(block.id)

    return ctx


def tokenize_inline(text: str) -> tuple[InlineToken, ...]:
    """Parse lightweight inline rich-text and Word field tokens."""

    if not text:
        return (InlineToken(kind="text", text=""),)
    tokens: list[InlineToken] = []
    cursor = 0
    for match in _INLINE_TOKEN.finditer(text):
        start, end = match.span()
        if start > cursor:
            tokens.append(InlineToken(kind="text", text=text[cursor:start]))
        if match.group("seq"):
            tokens.append(
                InlineToken(kind="seq", field_target=match.group("seq_name").strip())
            )
        elif match.group("ref"):
            tokens.append(
                InlineToken(kind="ref", field_target=match.group("ref_id").strip())
            )
        elif match.group("bold") is not None:
            tokens.append(
                InlineToken(kind="text", text=match.group("bold"), bold=True)
            )
        elif match.group("italic") is not None:
            tokens.append(
                InlineToken(kind="text", text=match.group("italic"), italic=True)
            )
        elif match.group("code") is not None:
            tokens.append(
                InlineToken(kind="text", text=match.group("code"), code=True)
            )
        elif match.group("sup") is not None:
            tokens.append(
                InlineToken(
                    kind="text",
                    text=match.group("sup"),
                    vert_align="superscript",
                )
            )
        elif match.group("sub") is not None:
            tokens.append(
                InlineToken(
                    kind="text",
                    text=match.group("sub"),
                    vert_align="subscript",
                )
            )
        cursor = end
    if cursor < len(text):
        tokens.append(InlineToken(kind="text", text=text[cursor:]))
    return tuple(tokens) or (InlineToken(kind="text", text=""),)


def append_run(
    paragraph: etree._Element,
    text: str,
    *,
    font: str = "",
    bold: bool = False,
    italic: bool = False,
    font_size: float | None = None,
    vert_align: str = "",
) -> etree._Element:
    """Append one formatted WordprocessingML run with explicit line breaks."""

    run = etree.SubElement(paragraph, w("r"))
    _apply_run_properties(
        run,
        font=font,
        bold=bold,
        italic=italic,
        font_size=font_size,
        vert_align=vert_align,
    )
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if index:
            etree.SubElement(run, w("br"))
        text_node = etree.SubElement(run, w("t"))
        if line != line.strip() or "  " in line:
            text_node.set(f"{{{XML_NS}}}space", "preserve")
        text_node.text = line
    return run


def append_field(
    paragraph: etree._Element,
    instruction: str,
    cached_value: str,
    *,
    font: str = "",
    bold: bool = False,
    italic: bool = False,
    font_size: float | None = None,
) -> None:
    """Append a complete OOXML complex field (begin / instrText / separate / value / end)."""

    begin_run = etree.SubElement(paragraph, w("r"))
    _apply_run_properties(
        begin_run, font=font, bold=bold, italic=italic, font_size=font_size
    )
    begin = etree.SubElement(begin_run, w("fldChar"))
    begin.set(w("fldCharType"), "begin")

    instr_run = etree.SubElement(paragraph, w("r"))
    _apply_run_properties(
        instr_run, font=font, bold=bold, italic=italic, font_size=font_size
    )
    instr = etree.SubElement(instr_run, w("instrText"))
    instr.set(f"{{{XML_NS}}}space", "preserve")
    instr.text = f" {instruction.strip()} "

    sep_run = etree.SubElement(paragraph, w("r"))
    _apply_run_properties(
        sep_run, font=font, bold=bold, italic=italic, font_size=font_size
    )
    sep = etree.SubElement(sep_run, w("fldChar"))
    sep.set(w("fldCharType"), "separate")

    append_run(
        paragraph,
        cached_value,
        font=font,
        bold=bold,
        italic=italic,
        font_size=font_size,
    )

    end_run = etree.SubElement(paragraph, w("r"))
    _apply_run_properties(
        end_run, font=font, bold=bold, italic=italic, font_size=font_size
    )
    end = etree.SubElement(end_run, w("fldChar"))
    end.set(w("fldCharType"), "end")


def append_bookmark_start(
    paragraph: etree._Element,
    bookmark_id: int,
    name: str,
) -> etree._Element:
    node = etree.SubElement(paragraph, w("bookmarkStart"))
    node.set(w("id"), str(bookmark_id))
    node.set(w("name"), name)
    return node


def append_bookmark_end(
    paragraph: etree._Element,
    bookmark_id: int,
) -> etree._Element:
    node = etree.SubElement(paragraph, w("bookmarkEnd"))
    node.set(w("id"), str(bookmark_id))
    return node


def _apply_run_properties(
    run: etree._Element,
    *,
    font: str = "",
    bold: bool = False,
    italic: bool = False,
    font_size: float | None = None,
    vert_align: str = "",
) -> None:
    if not (font or bold or italic or font_size is not None or vert_align):
        return
    run_properties = etree.SubElement(run, w("rPr"))
    if font:
        fonts = etree.SubElement(run_properties, w("rFonts"))
        for attribute in ("ascii", "hAnsi", "eastAsia"):
            fonts.set(w(attribute), font)
        fonts.set(w("hint"), "eastAsia")
        language = etree.SubElement(run_properties, w("lang"))
        language.set(w("eastAsia"), "zh-CN")
    if bold:
        etree.SubElement(run_properties, w("b"))
    if italic:
        etree.SubElement(run_properties, w("i"))
    if font_size is not None:
        half_points = str(round(font_size * 2))
        size = etree.SubElement(run_properties, w("sz"))
        size.set(w("val"), half_points)
        complex_size = etree.SubElement(run_properties, w("szCs"))
        complex_size.set(w("val"), half_points)
    if vert_align in {"superscript", "subscript"}:
        align = etree.SubElement(run_properties, w("vertAlign"))
        align.set(w("val"), vert_align)
