"""Update DOCX package image relationships, content types, and fields."""

from __future__ import annotations

from lxml import etree

from atomdocs import PresentationError
from atomdocs_docx_renderer.ooxml_namespaces import (
    CONTENT_TYPES_NS,
    NS,
    REL_NS,
    _xml,
    q,
    w,
)

def add_image_relationships(
    payload: bytes,
    images: tuple[tuple[str, str], ...],
) -> tuple[bytes, dict[str, str]]:
    root = etree.fromstring(payload)
    existing = {item.get("Id", "") for item in root}
    numeric = [
        int(item[3:])
        for item in existing
        if item.startswith("rId") and item[3:].isdigit()
    ]
    next_id = max(numeric, default=0) + 1
    relationships: dict[str, str] = {}
    for block_id, target in images:
        while f"rId{next_id}" in existing:
            next_id += 1
        relationship_id = f"rId{next_id}"
        node = etree.SubElement(root, q(REL_NS, "Relationship"))
        node.set("Id", relationship_id)
        node.set(
            "Type",
            "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
        )
        node.set("Target", target)
        relationships[block_id] = relationship_id
        existing.add(relationship_id)
        next_id += 1
    return _xml(root), relationships


def add_image_content_types(
    payload: bytes,
    images: tuple[tuple[str, str], ...],
) -> bytes:
    root = etree.fromstring(payload)
    known = {
        item.get("Extension", "").casefold(): item.get("ContentType", "")
        for item in root.findall(q(CONTENT_TYPES_NS, "Default"))
    }
    for filename, media_type in images:
        extension = filename.rsplit(".", 1)[-1].casefold()
        existing = known.get(extension)
        if existing is not None and existing != media_type:
            raise PresentationError(
                f"DOCX content type for .{extension} is {existing!r}, not {media_type!r}"
            )
        if existing is None:
            node = etree.SubElement(root, q(CONTENT_TYPES_NS, "Default"))
            node.set("Extension", extension)
            node.set("ContentType", media_type)
            known[extension] = media_type
    return _xml(root)


def enable_field_updates(payload: bytes) -> bytes:
    root = etree.fromstring(payload)
    updates = root.findall("./w:updateFields", NS)
    if updates:
        updates[0].set(w("val"), "true")
        for duplicate in updates[1:]:
            root.remove(duplicate)
    else:
        update = etree.Element(w("updateFields"))
        update.set(w("val"), "true")
        root.insert(0, update)
    return _xml(root)
