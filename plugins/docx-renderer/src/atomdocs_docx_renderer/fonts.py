"""Portable font embedding for WordprocessingML packages."""

from __future__ import annotations

import hashlib
import io
import re
import uuid
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

from fontTools.subset import Options as SubsetOptions, Subsetter
from fontTools.ttLib import TTFont
from lxml import etree

from atomdocs import PresentationError

from atomdocs_docx_renderer.ooxml import (
    CONTENT_TYPES_NS,
    REL_NS,
    R_NS,
    W_NS,
    q,
    w,
)


FONT_TABLE_PART = "word/fontTable.xml"
FONT_TABLE_RELATIONSHIPS_PART = "word/_rels/fontTable.xml.rels"
FONT_RELATIONSHIP_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/font"
)
OBFUSCATED_FONT_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.obfuscatedFont"
)
_FONT_NAMESPACE = uuid.UUID("5964397c-2a2c-48bb-891f-e566b60edc79")
_STYLE_ELEMENTS = {
    "regular": "embedRegular",
    "bold": "embedBold",
    "italic": "embedItalic",
    "bold_italic": "embedBoldItalic",
}
_BUILTIN_FONTS = {
    "builtin:noto-sans-cjk-sc-regular": (
        "NotoSansCJKsc-Regular.otf"
    ),
    "builtin:noto-sans-cjk-sc-bold": "NotoSansCJKsc-Bold.otf",
}


@dataclass(frozen=True, slots=True)
class EmbeddedFont:
    family: str
    style: str
    source: str
    payload: bytes
    fingerprint: str
    font_key: uuid.UUID
    part_name: str
    subsetted: bool = False


@dataclass(frozen=True, slots=True)
class FontPackageUpdate:
    font_table: bytes
    relationships: bytes
    content_types: bytes
    parts: dict[str, bytes]


def resolve_embedded_fonts(
    value: object,
    project_root: Path,
) -> tuple[EmbeddedFont, ...]:
    """Resolve renderer-owned font specs without exposing them to Core/Data."""

    if value in (None, (), []):
        return ()
    if not isinstance(value, (list, tuple)):
        raise PresentationError(
            "DOCX renderer embedded_fonts must be a list of font specifications"
        )
    result: list[EmbeddedFont] = []
    identities: set[tuple[str, str]] = set()
    for index, raw in enumerate(value):
        if not isinstance(raw, dict):
            raise PresentationError(
                f"DOCX embedded_fonts[{index}] must be an object"
            )
        unknown = set(raw) - {"family", "style", "source"}
        if unknown:
            raise PresentationError(
                f"unknown DOCX embedded font keys: {sorted(unknown)}"
            )
        family = raw.get("family")
        style = raw.get("style", "regular")
        source = raw.get("source")
        if not isinstance(family, str) or not family.strip():
            raise PresentationError(
                f"DOCX embedded_fonts[{index}].family must be a non-empty string"
            )
        if style not in _STYLE_ELEMENTS:
            raise PresentationError(
                f"DOCX embedded_fonts[{index}].style must be one of "
                f"{sorted(_STYLE_ELEMENTS)}"
            )
        if not isinstance(source, str) or not source.strip():
            raise PresentationError(
                f"DOCX embedded_fonts[{index}].source must be a non-empty string"
            )
        identity = (family.casefold(), style)
        if identity in identities:
            raise PresentationError(
                f"duplicate DOCX embedded font variant: {family} / {style}"
            )
        identities.add(identity)
        payload = _font_payload(source, project_root)
        _validate_font(payload, family, style, source)
        fingerprint = hashlib.sha256(payload).hexdigest()
        font_key = uuid.uuid5(
            _FONT_NAMESPACE,
            f"{family.casefold()}\0{style}\0{fingerprint}",
        )
        safe_family = re.sub(r"[^A-Za-z0-9]+", "-", family).strip("-").lower()
        filename = f"atomdocs-{safe_family}-{style}-{fingerprint[:12]}.odttf"
        result.append(
            EmbeddedFont(
                family=family,
                style=style,
                source=source,
                payload=payload,
                fingerprint=f"sha256:{fingerprint}",
                font_key=font_key,
                part_name=f"word/fonts/{filename}",
            )
        )
    families = {item.family.casefold() for item in result}
    missing_regular = sorted(
        {
            item.family
            for item in result
            if item.family.casefold() in families
            and not any(
                candidate.family.casefold() == item.family.casefold()
                and candidate.style == "regular"
                for candidate in result
            )
        }
    )
    if missing_regular:
        raise PresentationError(
            "DOCX embedded font families require a regular face: "
            f"{missing_regular}"
        )
    return tuple(result)


def embed_fonts(
    font_table_payload: bytes,
    relationships_payload: bytes | None,
    content_types_payload: bytes,
    fonts: tuple[EmbeddedFont, ...],
    existing_parts: set[str],
) -> FontPackageUpdate:
    """Add deterministic, license-checked embedded font parts to a DOCX."""

    font_table = etree.fromstring(font_table_payload)
    relationships = (
        etree.fromstring(relationships_payload)
        if relationships_payload is not None
        else etree.Element(q(REL_NS, "Relationships"), nsmap={None: REL_NS})
    )
    content_types = etree.fromstring(content_types_payload)
    relationship_ids = {
        node.get("Id", "")
        for node in relationships.findall(q(REL_NS, "Relationship"))
    }
    next_relationship_id = _next_relationship_id(relationship_ids)
    parts: dict[str, bytes] = {}
    for font in fonts:
        if font.part_name in existing_parts or font.part_name in parts:
            raise PresentationError(
                f"DOCX embedded font package part collision: {font.part_name}"
            )
        relationship_id = f"rId{next_relationship_id}"
        next_relationship_id += 1
        etree.SubElement(
            relationships,
            q(REL_NS, "Relationship"),
            Id=relationship_id,
            Type=FONT_RELATIONSHIP_TYPE,
            Target=font.part_name.removeprefix("word/"),
        )
        font_node = _font_node(font_table, font.family)
        element_name = _STYLE_ELEMENTS[font.style]
        for existing in font_node.findall(w(element_name)):
            font_node.remove(existing)
        embedded = etree.SubElement(font_node, w(element_name))
        embedded.set(q(R_NS, "id"), relationship_id)
        embedded.set(w("fontKey"), "{" + str(font.font_key).upper() + "}")
        if font.subsetted:
            embedded.set(w("subsetted"), "1")
        parts[font.part_name] = _obfuscate(font.payload, font.font_key)

    if not any(
        node.get("Extension", "").casefold() == "odttf"
        for node in content_types.findall(q(CONTENT_TYPES_NS, "Default"))
    ):
        etree.SubElement(
            content_types,
            q(CONTENT_TYPES_NS, "Default"),
            Extension="odttf",
            ContentType=OBFUSCATED_FONT_CONTENT_TYPE,
        )
    return FontPackageUpdate(
        font_table=_xml(font_table),
        relationships=_xml(relationships),
        content_types=_xml(content_types),
        parts=parts,
    )


def apply_east_asia_font(payload: bytes, family: str) -> bytes:
    """Bind East Asian text to one portable family while preserving Latin fonts."""

    parser = etree.XMLParser(remove_blank_text=False, resolve_entities=False)
    root = etree.fromstring(payload, parser=parser)
    r_fonts = root.xpath(".//w:rFonts", namespaces={"w": W_NS})
    for node in r_fonts:
        node.attrib.pop(w("eastAsiaTheme"), None)
        node.set(w("eastAsia"), family)
        node.set(w("hint"), "eastAsia")
    if root.tag == w("styles"):
        defaults = root.find(w("docDefaults"))
        if defaults is None:
            defaults = etree.Element(w("docDefaults"))
            root.insert(0, defaults)
        run_defaults = defaults.find(w("rPrDefault"))
        if run_defaults is None:
            run_defaults = etree.SubElement(defaults, w("rPrDefault"))
        run_properties = run_defaults.find(w("rPr"))
        if run_properties is None:
            run_properties = etree.SubElement(run_defaults, w("rPr"))
        default_fonts = run_properties.find(w("rFonts"))
        if default_fonts is None:
            default_fonts = etree.SubElement(run_properties, w("rFonts"))
        default_fonts.attrib.pop(w("eastAsiaTheme"), None)
        default_fonts.set(w("eastAsia"), family)
        default_fonts.set(w("hint"), "eastAsia")
    return _xml(root)


def _font_payload(source: str, project_root: Path) -> bytes:
    if source in _BUILTIN_FONTS:
        try:
            selected = distribution("mpl-font").locate_file(
                Path("mpl_font") / "fonts" / "noto" / _BUILTIN_FONTS[source]
            )
        except PackageNotFoundError as exc:
            raise PresentationError(
                "built-in DOCX fonts are unavailable; reinstall the DOCX renderer"
            ) from exc
        return Path(selected).read_bytes()
    if source.startswith("builtin:"):
        raise PresentationError(f"unknown built-in DOCX font source: {source}")
    selected = (project_root / source).resolve()
    try:
        selected.relative_to(project_root.resolve())
    except ValueError as exc:
        raise PresentationError(
            f"DOCX embedded font escapes the project root: {source}"
        ) from exc
    if not selected.is_file() or selected.suffix.casefold() not in {".otf", ".ttf"}:
        raise PresentationError(f"invalid DOCX embedded font source: {source}")
    return selected.read_bytes()


def _validate_font(payload: bytes, family: str, style: str, source: str) -> None:
    try:
        font = TTFont(io.BytesIO(payload), lazy=True)
        actual_family = font["name"].getBestFamilyName() or ""
        actual_style = (font["name"].getBestSubFamilyName() or "").casefold()
        fs_type = int(getattr(font.get("OS/2"), "fsType", 0))
    except Exception as exc:
        raise PresentationError(
            f"invalid DOCX embedded font {source}: {exc}"
        ) from exc
    finally:
        if "font" in locals():
            font.close()
    if actual_family.casefold() != family.casefold():
        raise PresentationError(
            f"DOCX embedded font family mismatch for {source}: "
            f"expected {family!r}, got {actual_family!r}"
        )
    expected_bold = style in {"bold", "bold_italic"}
    expected_italic = style in {"italic", "bold_italic"}
    if expected_bold != ("bold" in actual_style) or expected_italic != (
        "italic" in actual_style or "oblique" in actual_style
    ):
        raise PresentationError(
            f"DOCX embedded font style mismatch for {source}: "
            f"expected {style!r}, got {actual_style!r}"
        )
    if fs_type & 0x0002 or fs_type & 0x0200:
        raise PresentationError(
            "[QG-PRESENTATION-FONT-LICENSE] font license forbids portable "
            f"document embedding: {source} (fsType={fs_type})"
        )
    if fs_type & 0x0004 and not fs_type & 0x0008:
        raise PresentationError(
            "[QG-PRESENTATION-FONT-LICENSE] font permits preview/print only, "
            f"not editable DOCX embedding: {source} (fsType={fs_type})"
        )


def _font_node(root: etree._Element, family: str) -> etree._Element:
    nodes = root.xpath(
        "./w:font[@w:name=$family]",
        namespaces={"w": W_NS},
        family=family,
    )
    if nodes:
        return nodes[0]
    node = etree.SubElement(root, w("font"))
    node.set(w("name"), family)
    return node


def _next_relationship_id(identifiers: set[str]) -> int:
    numeric = [
        int(match.group(1))
        for identifier in identifiers
        if (match := re.fullmatch(r"rId(\d+)", identifier))
    ]
    return max(numeric, default=0) + 1


def _obfuscate(payload: bytes, key: uuid.UUID) -> bytes:
    if len(payload) < 32:
        raise PresentationError("DOCX embedded font payload is shorter than 32 bytes")
    result = bytearray(payload)
    mask = key.bytes[::-1]
    for index in range(32):
        result[index] ^= mask[index % 16]
    return bytes(result)


def subset_embedded_fonts(
    fonts: tuple[EmbeddedFont, ...],
    used_text: str,
) -> tuple[EmbeddedFont, ...]:
    """Subset embedded OTF/TTF fonts to characters actually used in the document.

    Preserves deterministic timestamps so repeated builds yield identical SHA-256 hashes.
    """

    if not fonts:
        return ()
    # Keep printable ASCII + common CJK punctuation + all document characters
    baseline = "".join(chr(code) for code in range(0x20, 0x7F))
    cjk_punct = "，。、；：？！“”‘’（）【】《》—…·－～％￥℃±×÷≤≥≠①②③④⑤⑥⑦⑧⑨⑩"
    unicodes = {ord(ch) for ch in (baseline + cjk_punct + used_text) if ord(ch) >= 0x20}
    subsetted_fonts: list[EmbeddedFont] = []
    for item in fonts:
        try:
            font = TTFont(io.BytesIO(item.payload), recalcTimestamp=False)
            options = SubsetOptions()
            options.layout_features = ["*"]
            options.name_IDs = ["*"]
            options.notdef_outline = True
            options.glyph_names = False
            options.desubroutinize = False
            subsetter = Subsetter(options=options)
            subsetter.populate(unicodes=unicodes)
            subsetter.subset(font)
            if "head" in font:
                font["head"].created = 0
                font["head"].modified = 0
            buffer = io.BytesIO()
            font.save(buffer)
            font.close()
            subset_payload = buffer.getvalue()
        except Exception as exc:
            raise PresentationError(
                f"failed to subset DOCX embedded font {item.source}: {exc}"
            ) from exc
        fingerprint = hashlib.sha256(subset_payload).hexdigest()
        font_key = uuid.uuid5(
            _FONT_NAMESPACE,
            f"{item.family.casefold()}\0{item.style}\0subset\0{fingerprint}",
        )
        safe_family = re.sub(r"[^A-Za-z0-9]+", "-", item.family).strip("-").lower()
        filename = f"atomdocs-{safe_family}-{item.style}-sub-{fingerprint[:12]}.odttf"
        subsetted_fonts.append(
            EmbeddedFont(
                family=item.family,
                style=item.style,
                source=item.source,
                payload=subset_payload,
                fingerprint=f"sha256:{fingerprint}",
                font_key=font_key,
                part_name=f"word/fonts/{filename}",
                subsetted=True,
            )
        )
    return tuple(subsetted_fonts)


def collect_ooxml_text(*xml_payloads: bytes) -> str:
    """Extract all text characters from OOXML story XML payloads for font subsetting."""

    parser = etree.XMLParser(resolve_entities=False)
    chunks: list[str] = []
    for payload in xml_payloads:
        try:
            root = etree.fromstring(payload, parser=parser)
        except etree.XMLSyntaxError:
            continue
        chunks.extend(root.xpath(".//w:t/text()", namespaces={"w": W_NS}))
    return "".join(chunks)


def _xml(root: etree._Element) -> bytes:
    return etree.tostring(root, encoding="UTF-8", xml_declaration=True)
