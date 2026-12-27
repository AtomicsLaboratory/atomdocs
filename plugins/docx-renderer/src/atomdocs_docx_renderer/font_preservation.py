"""Preserve licensed, already-embedded DOCX fonts across format conversion."""
from copy import deepcopy
import hashlib
import io
import posixpath
from pathlib import PurePosixPath
import zipfile
from lxml import etree as E
from atomdocs import PresentationError
from .fonts import FONT_RELATIONSHIP_TYPE, FONT_TABLE_PART, FONT_TABLE_RELATIONSHIPS_PART
from .ooxml import CONTENT_TYPES_NS, REL_NS, R_NS, W_NS, q, w


def _xml(payload: bytes):
    return E.fromstring(payload, E.XMLParser(resolve_entities=False))


def restore_embedded_fonts(original: bytes, converted: bytes) -> bytes:
    """Copy existing embedding payloads and keys without changing font data."""
    with zipfile.ZipFile(io.BytesIO(original)) as source, zipfile.ZipFile(io.BytesIO(converted)) as target:
        if FONT_TABLE_PART not in source.namelist():
            return converted
        source_fonts = _xml(source.read(FONT_TABLE_PART))
        embedded = source_fonts.xpath("./w:font/*[starts-with(local-name(), 'embed')]", namespaces={"w": W_NS})
        if not embedded:
            return converted
        source_rels = {r.get("Id"): r for r in _xml(source.read(FONT_TABLE_RELATIONSHIPS_PART))}
        source_types = _xml(source.read("[Content_Types].xml"))
        defaults = {r.get("Extension"): r.get("ContentType") for r in source_types.findall(q(CONTENT_TYPES_NS, "Default"))}
        overrides = {r.get("PartName"): r.get("ContentType") for r in source_types.findall(q(CONTENT_TYPES_NS, "Override"))}
        fonts = _xml(target.read(FONT_TABLE_PART))
        rels = (_xml(target.read(FONT_TABLE_RELATIONSHIPS_PART))
                if FONT_TABLE_RELATIONSHIPS_PART in target.namelist()
                else E.Element(q(REL_NS, "Relationships"), nsmap={None: REL_NS}))
        types = _xml(target.read("[Content_Types].xml"))
        ids = {r.get("Id") for r in rels}
        parts = {}
        for embedding in embedded:
            relationship = source_rels.get(embedding.get(q(R_NS, "id")))
            if relationship is None or relationship.get("TargetMode") == "External" or relationship.get("Type") != FONT_RELATIONSHIP_TYPE:
                raise PresentationError("embedded font must resolve to a local font relationship")
            name = posixpath.normpath(posixpath.join("word", relationship.get("Target", "")))
            if name.startswith("/") or name.startswith("../"):
                raise PresentationError("embedded font relationship escapes the DOCX package")
            data = source.read(name)
            suffix = PurePosixPath(name).suffix
            content_type = overrides.get("/" + name) or defaults.get(suffix.lstrip("."))
            if not content_type:
                raise PresentationError("embedded font has no content type")
            part = "word/fonts/preserved-" + hashlib.sha256(data).hexdigest() + suffix
            if part in target.namelist() and target.read(part) != data:
                raise PresentationError("preserved font part collision")
            if part not in target.namelist():
                parts[part] = data
            if not any(node.get("PartName") == "/" + part for node in types):
                E.SubElement(types, q(CONTENT_TYPES_NS, "Override"), PartName="/" + part, ContentType=content_type)
            rid = "rIdAtomDocsFont" + str(len(ids) + 1)
            while rid in ids:
                rid += "_"
            ids.add(rid)
            E.SubElement(rels, q(REL_NS, "Relationship"), Id=rid, Type=FONT_RELATIONSHIP_TYPE, Target=part.removeprefix("word/"))
            family = embedding.getparent().get(w("name"))
            matches = [node for node in fonts if node.get(w("name")) == family]
            font = matches[0] if matches else E.SubElement(fonts, w("font"), {w("name"): family})
            for old in font.findall(embedding.tag):
                font.remove(old)
            copy = deepcopy(embedding)
            copy.set(q(R_NS, "id"), rid)
            font.append(copy)
        replacements = {
            FONT_TABLE_PART: E.tostring(fonts, encoding="utf-8", xml_declaration=True),
            FONT_TABLE_RELATIONSHIPS_PART: E.tostring(rels, encoding="utf-8", xml_declaration=True),
            "[Content_Types].xml": E.tostring(types, encoding="utf-8", xml_declaration=True),
        }
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.comment = target.comment
            for info in target.infolist():
                archive.writestr(info, replacements.pop(info.filename, target.read(info.filename)))
            for name, data in {**replacements, **parts}.items():
                info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, data)
        return output.getvalue()
