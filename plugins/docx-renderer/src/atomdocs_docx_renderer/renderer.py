"""Reference-template DOCX Presentation backend."""

from __future__ import annotations

import io
import os
from pathlib import Path
import re
import tempfile
import zipfile
from dataclasses import dataclass
from xml.etree import ElementTree as ET
from atomdocs import PresentationError, RenderRequest, TargetDocument, target_document
from atomdocs_docx_renderer.libreoffice_fields import refresh_docx_indexes

from atomdocs_docx_renderer.fonts import (
    FONT_TABLE_PART,
    FONT_TABLE_RELATIONSHIPS_PART,
    apply_east_asia_font,
    collect_ooxml_text,
    embed_fonts,
    resolve_embedded_fonts,
    subset_embedded_fonts,
)
from atomdocs_docx_renderer.ooxml import (
    add_image_content_types,
    add_image_relationships,
    create_list_numbering,
    enable_field_updates,
    replace_native_slots,
    resolve_styles,
    validate_native_slot_coverage,
)


DOCUMENT_PART = "word/document.xml"
STYLES_PART = "word/styles.xml"
RELATIONSHIPS_PART = "word/_rels/document.xml.rels"
CONTENT_TYPES_PART = "[Content_Types].xml"
NUMBERING_PART = "word/numbering.xml"
SETTINGS_PART = "word/settings.xml"
CORE_PROPERTIES_PART = "docProps/core.xml"
_CORE_PROPERTY_TAGS = {
    "title": "{http://purl.org/dc/elements/1.1/}title",
    "subject": "{http://purl.org/dc/elements/1.1/}subject",
    "creator": "{http://purl.org/dc/elements/1.1/}creator",
    "keywords": (
        "{http://schemas.openxmlformats.org/package/2006/metadata/"
        "core-properties}keywords"
    ),
    "description": "{http://purl.org/dc/elements/1.1/}description",
    "last_modified_by": (
        "{http://schemas.openxmlformats.org/package/2006/metadata/"
        "core-properties}lastModifiedBy"
    ),
    "category": (
        "{http://schemas.openxmlformats.org/package/2006/metadata/"
        "core-properties}category"
    ),
    "content_status": (
        "{http://schemas.openxmlformats.org/package/2006/metadata/"
        "core-properties}contentStatus"
    ),
}


@dataclass(frozen=True, slots=True)
class DocxRenderer:
    """Compile Content into a WordprocessingML package Target Document."""

    name: str = "docx"
    version: str = "1.0.0a11"
    target_formats: frozenset[str] = frozenset({"docx"})
    capabilities: frozenset[str] = frozenset(
        {
            "document",
            "heading",
            "paragraph",
            "code",
            "list",
            "table",
            "media",
            "reference-template",
            "native-style",
        }
    )

    def render(self, request: RenderRequest) -> TargetDocument:
        template = request.profile.template
        if template is None:
            raise PresentationError("DOCX Profile requires a Presentation Template")
        options = _options(request.profile.options)
        try:
            with zipfile.ZipFile(template) as source:
                names = set(source.namelist())
                missing = {DOCUMENT_PART, STYLES_PART} - names
                if missing:
                    raise PresentationError(
                        f"invalid DOCX template; missing package parts: {sorted(missing)}"
                    )
                styles_payload = source.read(STYLES_PART)
                embedded_fonts = resolve_embedded_fonts(
                    options["embedded_fonts"],
                    request.project_root,
                )
                east_asia_font = options["east_asia_font"]
                if east_asia_font:
                    embedded_families = {
                        font.family.casefold() for font in embedded_fonts
                    }
                    if east_asia_font.casefold() not in embedded_families:
                        raise PresentationError(
                            "DOCX renderer east_asia_font must name an embedded "
                            f"font family: {east_asia_font!r}"
                        )
                    styles_payload = apply_east_asia_font(
                        styles_payload,
                        east_asia_font,
                    )
                _validate_required_fonts(
                    styles_payload,
                    options["required_fonts"],
                )
                blocks = request.content.blocks
                media_parts, relationship_specs, content_type_specs, media_dimensions = _media_parts(
                    request,
                    names,
                )
                relationship_ids: dict[str, str] = {}
                replacements: dict[str, bytes] = {}
                additional_parts: dict[str, bytes] = {}
                if styles_payload != source.read(STYLES_PART):
                    replacements[STYLES_PART] = styles_payload
                if request.publication_metadata:
                    if CORE_PROPERTIES_PART not in names:
                        raise PresentationError(
                            "invalid DOCX template for Publication Metadata; "
                            f"missing package part: {CORE_PROPERTIES_PART}"
                        )
                    replacements[CORE_PROPERTIES_PART] = _core_properties(
                        source.read(CORE_PROPERTIES_PART),
                        request.publication_metadata,
                    )
                if options["update_fields"]:
                    if SETTINGS_PART not in names:
                        raise PresentationError(
                            "invalid DOCX template for field updates; missing "
                            f"package part: {SETTINGS_PART}"
                        )
                    replacements[SETTINGS_PART] = enable_field_updates(
                        source.read(SETTINGS_PART)
                    )
                if media_parts:
                    required_parts = {RELATIONSHIPS_PART, CONTENT_TYPES_PART}
                    missing_media_parts = required_parts - names
                    if missing_media_parts:
                        raise PresentationError(
                            "invalid DOCX template for Media; missing package parts: "
                            f"{sorted(missing_media_parts)}"
                        )
                    relationships, relationship_ids = add_image_relationships(
                        source.read(RELATIONSHIPS_PART),
                        relationship_specs,
                    )
                    content_types = add_image_content_types(
                        replacements.get(
                            CONTENT_TYPES_PART,
                            source.read(CONTENT_TYPES_PART),
                        ),
                        content_type_specs,
                    )
                    replacements[RELATIONSHIPS_PART] = relationships
                    replacements[CONTENT_TYPES_PART] = content_types
                styles = resolve_styles(
                    styles_payload,
                    blocks,
                    _block_style_bindings(request),
                )
                physical_properties = _physical_properties(request)
                numbering_ids: dict[str, int] = {}
                if any(
                    block.kind in {"ordered_list", "unordered_list"}
                    and physical_properties.get(block.id, {}).get("numbering")
                    for block in blocks
                ):
                    if NUMBERING_PART not in names:
                        raise PresentationError(
                            "invalid DOCX template for lists; missing "
                            f"package part: {NUMBERING_PART}"
                        )
                    numbering, numbering_ids = create_list_numbering(
                        source.read(NUMBERING_PART),
                        styles_payload,
                        blocks,
                        physical_properties,
                    )
                    replacements[NUMBERING_PART] = numbering
                document_source = source.read(DOCUMENT_PART)
                if east_asia_font:
                    document_source = apply_east_asia_font(
                        document_source,
                        east_asia_font,
                    )
                native_slots = request.profile.layout.get("native_slots")
                if not native_slots or not request.profile.native_bindings:
                    raise PresentationError(
                        "DOCX Profile requires native_slots and a native binding table"
                    )
                selected_slots = tuple(native_slots)
                validate_native_slot_coverage(blocks, selected_slots)
                native_targets = {
                    binding.id: binding.target
                    for binding in request.profile.native_bindings
                }
                slots_by_part = _native_slots_by_part(
                    selected_slots,
                    native_targets,
                )
                for part, part_slots in slots_by_part.items():
                    if part not in names:
                        raise PresentationError(
                            f"DOCX native slot package part is missing: {part}"
                        )
                    payload = (
                        document_source
                        if part == DOCUMENT_PART
                        else replacements.get(part, source.read(part))
                    )
                    replacements[part] = replace_native_slots(
                        payload,
                        blocks,
                        part_slots,
                        native_targets,
                        styles,
                        relationship_ids,
                        physical_properties,
                        numbering_ids,
                        media_dimensions=media_dimensions,
                        part=part,
                        require_complete=False,
                    )
                document = replacements.get(DOCUMENT_PART, document_source)
                if east_asia_font:
                    document = apply_east_asia_font(document, east_asia_font)
                replacements[DOCUMENT_PART] = document
                if east_asia_font:
                    for part_name in names:
                        if not re.fullmatch(
                            r"word/(?:header|footer|footnotes|endnotes)\d*\.xml",
                            part_name,
                        ):
                            continue
                        replacements[part_name] = apply_east_asia_font(
                            replacements.get(part_name, source.read(part_name)),
                            east_asia_font,
                        )
                if embedded_fonts:
                    required_font_parts = {FONT_TABLE_PART, CONTENT_TYPES_PART}
                    missing_font_parts = required_font_parts - names
                    if missing_font_parts:
                        raise PresentationError(
                            "invalid DOCX template for embedded fonts; missing "
                            f"package parts: {sorted(missing_font_parts)}"
                        )
                    final_fonts = embedded_fonts
                    if options["subset_embedded_fonts"]:
                        story_payloads = [replacements[DOCUMENT_PART]]
                        for part_name in names:
                            if re.fullmatch(
                                r"word/(?:header|footer|footnotes|endnotes)\d*\.xml",
                                part_name,
                            ):
                                story_payloads.append(
                                    replacements.get(part_name, source.read(part_name))
                                )
                        used_text = collect_ooxml_text(*story_payloads)
                        final_fonts = subset_embedded_fonts(embedded_fonts, used_text)
                    font_update = embed_fonts(
                        source.read(FONT_TABLE_PART),
                        (
                            source.read(FONT_TABLE_RELATIONSHIPS_PART)
                            if FONT_TABLE_RELATIONSHIPS_PART in names
                            else None
                        ),
                        replacements.get(
                            CONTENT_TYPES_PART,
                            source.read(CONTENT_TYPES_PART),
                        ),
                        final_fonts,
                        names,
                    )
                    replacements[FONT_TABLE_PART] = font_update.font_table
                    replacements[CONTENT_TYPES_PART] = font_update.content_types
                    if FONT_TABLE_RELATIONSHIPS_PART in names:
                        replacements[FONT_TABLE_RELATIONSHIPS_PART] = (
                            font_update.relationships
                        )
                    else:
                        additional_parts[FONT_TABLE_RELATIONSHIPS_PART] = (
                            font_update.relationships
                        )
                    additional_parts.update(font_update.parts)
                output = io.BytesIO()
                with zipfile.ZipFile(output, "w") as destination:
                    destination.comment = source.comment
                    for info in source.infolist():
                        payload = replacements.get(
                            info.filename,
                            source.read(info.filename),
                        )
                        destination.writestr(info, payload)
                    for part_name, payload in media_parts.items():
                        destination.writestr(_new_part_info(part_name), payload)
                    for part_name, payload in additional_parts.items():
                        destination.writestr(_new_part_info(part_name), payload)
        except zipfile.BadZipFile as exc:
            raise PresentationError(f"invalid DOCX template {template}: {exc}") from exc
        except OSError as exc:
            raise PresentationError(f"cannot render DOCX template {template}: {exc}") from exc
        assert request.lowered is not None
        payload = output.getvalue()
        if options["refresh_indexes"]:
            executable = os.environ.get("ATOMDOCS_SOFFICE", "")
            if not executable:
                raise PresentationError(
                    "DOCX refresh_indexes requires ATOMDOCS_SOFFICE to select LibreOffice"
                )
            jobs = request.project_root / ".atomdocs" / "docx-index-jobs"
            jobs.mkdir(parents=True, exist_ok=True)
            job = Path(tempfile.mkdtemp(prefix="publication-", dir=jobs))
            source_path = job / "publication.docx"
            source_path.write_bytes(payload)
            refreshed = refresh_docx_indexes(
                source_path, job / "refreshed.docx", soffice=Path(executable),
                working_directory=job / "engine",
            )
            payload = refreshed.output.read_bytes()
        return target_document(
            "docx",
            "wordprocessingml-package",
            payload,
            request.lowered.fingerprint,
            request.publication_metadata,
        )


def _native_slots_by_part(
    slots: tuple[dict[str, object], ...],
    native_targets: dict[str, str],
) -> dict[str, tuple[dict[str, object], ...]]:
    grouped: dict[str, list[dict[str, object]]] = {}
    for slot in slots:
        mode = str(slot.get("mode", ""))
        target_ids = (
            (str(slot.get("target_start", "")), str(slot.get("target_end", "")))
            if mode == "range"
            else (str(slot.get("target", "")),)
        )
        try:
            targets = [native_targets[target_id] for target_id in target_ids]
        except KeyError as exc:
            raise PresentationError(
                f"DOCX native slot selects unknown binding {exc.args[0]!r}"
            ) from exc
        parts = {target.partition("::")[0] for target in targets}
        if len(parts) != 1 or "" in parts:
            raise PresentationError(
                "DOCX native slot targets must belong to one package part"
            )
        part = parts.pop()
        grouped.setdefault(part, []).append(slot)
    return {part: tuple(items) for part, items in grouped.items()}


def _core_properties(
    payload: bytes,
    metadata: tuple[tuple[str, str], ...],
) -> bytes:
    unknown = sorted({key for key, _ in metadata} - set(_CORE_PROPERTY_TAGS))
    if unknown:
        raise PresentationError(
            "unsupported DOCX Publication Metadata keys: "
            f"{unknown}"
        )
    ET.register_namespace(
        "cp",
        "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
    )
    ET.register_namespace("dc", "http://purl.org/dc/elements/1.1/")
    ET.register_namespace("dcterms", "http://purl.org/dc/terms/")
    ET.register_namespace("dcmitype", "http://purl.org/dc/dcmitype/")
    ET.register_namespace(
        "xsi",
        "http://www.w3.org/2001/XMLSchema-instance",
    )
    root = ET.fromstring(payload)
    for key, value in metadata:
        tag = _CORE_PROPERTY_TAGS[key]
        node = root.find(tag)
        if node is None:
            node = ET.SubElement(root, tag)
        node.text = value
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _options(value: dict[str, object]) -> dict[str, object]:
    unknown = set(value) - {
        "east_asia_font",
        "embedded_fonts",
        "required_fonts",
        "update_fields",
        "refresh_indexes",
        "subset_embedded_fonts",
    }
    if unknown:
        raise PresentationError(f"unknown DOCX renderer options: {sorted(unknown)}")
    required_fonts = value.get("required_fonts", ())
    if (
        isinstance(required_fonts, (str, bytes))
        or not isinstance(required_fonts, (list, tuple))
        or any(not isinstance(item, str) or not item for item in required_fonts)
    ):
        raise PresentationError(
            "DOCX renderer required_fonts must be a list of non-empty names"
        )
    update_fields = value.get("update_fields", False)
    if not isinstance(update_fields, bool):
        raise PresentationError("DOCX renderer update_fields must be a boolean")
    refresh_indexes = value.get("refresh_indexes", False)
    if not isinstance(refresh_indexes, bool):
        raise PresentationError("DOCX renderer refresh_indexes must be a boolean")
    subset_embedded = value.get("subset_embedded_fonts", True)
    if not isinstance(subset_embedded, bool):
        raise PresentationError(
            "DOCX renderer subset_embedded_fonts must be a boolean"
        )
    east_asia_font = value.get("east_asia_font", "")
    if not isinstance(east_asia_font, str):
        raise PresentationError("DOCX renderer east_asia_font must be a string")
    return {
        "east_asia_font": east_asia_font.strip(),
        "embedded_fonts": value.get("embedded_fonts", ()),
        "required_fonts": tuple(required_fonts),
        "update_fields": update_fields,
        "refresh_indexes": refresh_indexes,
        "subset_embedded_fonts": subset_embedded,
    }


def _validate_required_fonts(payload: bytes, required_fonts: object) -> None:
    declared = set(
        re.findall(
            rb"<w:rFonts[^>]+(?:w:ascii|w:hAnsi|w:eastAsia)=\"([^\"]+)\"",
            payload,
        )
    )
    names = {item.decode("utf-8") for item in declared}
    missing = set(required_fonts) - names
    if missing:
        raise PresentationError(
            "[QG-PRESENTATION-FONT] DOCX template does not explicitly declare "
            f"required fonts: {sorted(missing)}"
        )


def _block_style_bindings(request: RenderRequest) -> dict[str, str]:
    assert request.lowered is not None
    return {
        block.id: block.physical_style
        for block in request.lowered.blocks
        if block.physical_style is not None
    }


def _physical_properties(request: RenderRequest) -> dict[str, dict[str, object]]:
    assert request.lowered is not None
    return {
        block.id: dict(block.physical_properties)
        for block in request.lowered.blocks
        if block.physical_properties
    }


def _media_parts(
    request: RenderRequest,
    existing_parts: set[str],
) -> tuple[
    dict[str, bytes],
    tuple[tuple[str, str], ...],
    tuple[tuple[str, str], ...],
    dict[str, tuple[int, int]],
]:
    parts: dict[str, bytes] = {}
    relationships: list[tuple[str, str]] = []
    content_types: list[tuple[str, str]] = []
    dimensions: dict[str, tuple[int, int]] = {}
    for block in request.content.blocks:
        if block.kind != "media":
            continue
        if block.resource_id is None:
            raise PresentationError(f"Media Block {block.id!r} has no Resource")
        resource = request.content.resource(block.resource_id)
        suffix = resource.path.suffix.casefold()
        if not suffix:
            raise PresentationError(f"Resource {resource.id!r} has no file extension")
        safe_id = re.sub(r"[^A-Za-z0-9_.-]", "-", block.id)
        digest = resource.fingerprint.split(":", 1)[-1][:12]
        filename = f"atomdocs-{safe_id}-{digest}{suffix}"
        part_name = f"word/media/{filename}"
        if part_name in existing_parts or part_name in parts:
            raise PresentationError(f"DOCX media package part collision: {part_name}")
        raw_bytes = resource.path.read_bytes()
        parts[part_name] = raw_bytes
        relationships.append((block.id, f"media/{filename}"))
        content_types.append((filename, resource.media_type))
        size = _probe_image_size(raw_bytes)
        if size is not None:
            dimensions[block.id] = size
    return parts, tuple(relationships), tuple(content_types), dimensions


def _probe_image_size(payload: bytes) -> tuple[int, int] | None:
    """Detect natural pixel (width, height) for raster images without failing on vector formats."""

    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(io.BytesIO(payload)) as image:
            width, height = image.size
            if width > 0 and height > 0:
                return int(width), int(height)
    except Exception:
        return None
    return None


def _new_part_info(part_name: str) -> zipfile.ZipInfo:
    """Create a reproducible, compressed package entry for renderer-owned parts."""

    info = zipfile.ZipInfo(part_name, date_time=(1980, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o600 << 16
    return info
