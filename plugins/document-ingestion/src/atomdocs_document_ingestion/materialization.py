"""Materialize descriptive Source documents into governed Content materials."""

from __future__ import annotations

import io
import json
import mimetypes
import re
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from xml.etree import ElementTree

from pypdf import PdfReader

from atomdocs import Source, resource_bytes, fingerprint_bytes, IngestionError, MaterialProjectionRequest


WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
DRAWING_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS = {
    "w": WORD_NS,
    "r": REL_NS,
    "a": DRAWING_NS,
    "pr": PACKAGE_REL_NS,
}


@dataclass(frozen=True, slots=True)
class _DocxParagraphStyle:
    name: str
    aliases: tuple[str, ...]
    based_on: str
    outline_level: int | None


@dataclass(frozen=True, slots=True)
class _DocxUnit:
    kind: str
    locator: str
    markdown: str
    role: str | None = None


@dataclass(frozen=True, slots=True)
class MaterialAsset:
    path: str
    media_type: str
    fingerprint: str
    source_locator: str


@dataclass(frozen=True, slots=True)
class MaterializationResult:
    id: str
    title: str
    content: str
    assets: str
    dataset: str
    source: str
    source_fingerprint: str
    extraction_status: str
    size_bytes: int
    extracted_assets: tuple[MaterialAsset, ...]
    segment_count: int
    diagnostic: str | None = None
    content_fingerprint: str = ""

    def as_dict(self) -> dict[str, object]:
        return {
            **asdict(self),
            "extracted_assets": [asdict(item) for item in self.extracted_assets],
        }


def materialize_source(
    project_root: Path,
    *,
    dataset_id: str,
    source: Source,
    material_id: str,
    title: str,
) -> MaterializationResult:
    """Extract one Source into ``materials/<id>/content.md`` and ``assets/``."""

    project_root = project_root.resolve()
    selected_id = _safe_id(material_id)
    selected_title = title.strip() or source.id
    material_dir = (project_root / "materials" / selected_id).resolve()
    try:
        material_dir.relative_to(project_root.resolve())
    except ValueError as exc:
        raise IngestionError("Material path escapes the Project") from exc
    material_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = material_dir / "assets"
    assets_dir.mkdir(exist_ok=True)

    content_path = material_dir / "content.md"
    content_path.write_text(
        _placeholder_markdown(
            selected_title,
            "原始材料已登记，正在提取可引用内容。",
        ),
        encoding="utf-8",
    )
    size_bytes = source.path.stat().st_size if source.path is not None else 0
    diagnostic: str | None = None
    extraction_status = "extracted"
    try:
        payload, media_type, filename = _source_payload(source)
        suffix = Path(filename).suffix.casefold()
        if suffix == ".docx" or media_type == (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ):
            markdown, assets, segment_count = _materialize_docx(payload, assets_dir)
        elif suffix == ".pdf" or media_type == "application/pdf":
            markdown, assets, segment_count = _materialize_pdf(payload, assets_dir)
        elif media_type.startswith("image/"):
            asset = _write_asset(
                assets_dir,
                payload,
                suffix=suffix,
                source_locator="document",
                index=1,
            )
            markdown = (
                f"# {selected_title}\n\n"
                f"![{selected_title}](assets/{Path(asset.path).name})\n"
            )
            assets = (asset,)
            segment_count = 1
        elif media_type.startswith("text/") or suffix in {".md", ".markdown", ".txt"}:
            markdown = payload.decode("utf-8-sig")
            markdown = markdown.rstrip() + "\n"
            assets = ()
            segment_count = len(
                [line for line in markdown.splitlines() if line.strip()]
            )
        else:
            extraction_status = "source_only"
            markdown = _placeholder_markdown(
                selected_title,
                "该格式暂未提取正文；原始文件仍由 Source 保留。",
            )
            assets = ()
            segment_count = 0
    except (OSError, UnicodeError, IngestionError, ValueError, zipfile.BadZipFile) as exc:
        extraction_status = "failed"
        diagnostic = str(exc)
        markdown = _placeholder_markdown(
            selected_title,
            "正文提取未完成；原始文件仍由 Source 保留。",
        )
        assets = ()
        segment_count = 0
        assets_dir.mkdir(exist_ok=True)

    content_path.write_text(markdown, encoding="utf-8")
    result = MaterializationResult(
        id=selected_id,
        title=selected_title,
        content=content_path.relative_to(project_root).as_posix(),
        assets=assets_dir.relative_to(project_root).as_posix(),
        dataset=dataset_id,
        source=source.id,
        source_fingerprint=source.fingerprint,
        extraction_status=extraction_status,
        size_bytes=len(payload) if "payload" in locals() else size_bytes,
        extracted_assets=assets,
        segment_count=segment_count,
        diagnostic=diagnostic,
        content_fingerprint=fingerprint_bytes(content_path.read_bytes()),
    )
    (material_dir / "material.json").write_text(
        json.dumps(result.as_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return result


def _placeholder_markdown(title: str, message: str) -> str:
    return (
        f"# {title}\n\n"
        "<!-- atomdocs-material-placeholder -->\n"
        f"> {message}\n"
    )


def _source_payload(source: Source) -> tuple[bytes, str, str]:
    if source.path is not None:
        return source.path.read_bytes(), source.media_type, source.path.name
    resources = tuple(source.iter_resources())
    if len(resources) != 1:
        raise IngestionError(
            f"Virtual Source {source.id!r} must expose one document resource "
            "before it can become a Material"
        )
    resource = resources[0]
    return resource_bytes(resource), resource.media_type, resource.id


def _materialize_docx(
    payload: bytes,
    assets_dir: Path,
) -> tuple[str, tuple[MaterialAsset, ...], int]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
        document = ElementTree.fromstring(archive.read("word/document.xml"))
    except (KeyError, OSError, zipfile.BadZipFile, ElementTree.ParseError) as exc:
        raise IngestionError(f"Cannot read DOCX material: {exc}") from exc
    relationships = _docx_relationships(archive)
    paragraph_styles = _docx_paragraph_styles(archive)
    units: list[_DocxUnit] = []
    assets: list[MaterialAsset] = []
    paragraph_index = 0
    table_index = 0
    toc_index = 0
    body = document.find("w:body", NS)
    if body is None:
        raise IngestionError("DOCX material has no document body")
    for child in body:
        local_name = child.tag.rsplit("}", 1)[-1]
        if local_name == "p":
            paragraph_index += 1
            locator = f"paragraph:{paragraph_index}"
            text = "".join(node.text or "" for node in child.findall(".//w:t", NS)).strip()
            style = child.find("./w:pPr/w:pStyle", NS)
            style_id = (
                style.get(f"{{{WORD_NS}}}val", "")
                if style is not None
                else ""
            )
            style_chain = _docx_style_chain(style_id, paragraph_styles)
            toc_level = _docx_toc_level(style_id, style_chain)
            caption_role = _docx_caption_role(text, style_id, style_chain)
            if text:
                heading_level = _docx_heading_level(
                    child,
                    style_id,
                    paragraph_styles,
                )
                if toc_level is not None:
                    toc_index += 1
                    units.append(
                        _DocxUnit(
                            "toc",
                            f"toc:1/entry:{toc_index}/level:{toc_level}",
                            text,
                            "source-toc-title" if toc_level == 0 else "source-toc",
                        )
                    )
                elif caption_role is not None:
                    units.append(
                        _DocxUnit("caption", locator, text, caption_role)
                    )
                elif heading_level is not None:
                    units.append(
                        _DocxUnit(
                            "heading",
                            locator,
                            f"{'#' * heading_level} {text}",
                            "source-heading",
                        )
                    )
                elif child.find("./w:pPr/w:numPr", NS) is not None:
                    units.append(_DocxUnit("paragraph", locator, f"- {text}"))
                else:
                    units.append(_DocxUnit("paragraph", locator, text))
            for blip in child.findall(".//a:blip", NS):
                relationship_id = blip.get(f"{{{REL_NS}}}embed", "")
                target = relationships.get(relationship_id)
                if not target:
                    continue
                member = f"word/{target.lstrip('/')}"
                try:
                    image_payload = archive.read(member)
                except KeyError:
                    continue
                asset = _write_asset(
                    assets_dir,
                    image_payload,
                    suffix=Path(target).suffix,
                    source_locator=f"{locator}/relationship:{relationship_id}",
                    index=len(assets) + 1,
                )
                assets.append(asset)
                units.append(
                    _DocxUnit(
                        "media",
                        asset.source_locator,
                        f"![{_docx_image_alt(child, len(assets))}]"
                        f"(assets/{Path(asset.path).name})",
                        "source-figure",
                    )
                )
        elif local_name == "tbl":
            table_index += 1
            rows = []
            for row in child.findall("./w:tr", NS):
                cells = [
                    " ".join(
                        text
                        for text in (
                            "".join(node.text or "" for node in cell.findall(".//w:t", NS)).strip(),
                        )
                        if text
                    )
                    for cell in row.findall("./w:tc", NS)
                ]
                if cells:
                    rows.append(cells)
            if rows:
                width = max(len(row) for row in rows)
                normalized = [row + [""] * (width - len(row)) for row in rows]
                lines = [
                    "| " + " | ".join(normalized[0]) + " |",
                    "| " + " | ".join("---" for _ in range(width)) + " |",
                    *("| " + " | ".join(row) + " |" for row in normalized[1:]),
                ]
                units.append(
                    _DocxUnit(
                        "table",
                        f"table:{table_index}",
                        "\n".join(lines),
                        "source-table",
                    )
                )
    blocks = _render_docx_units(units)
    return "\n\n".join(blocks).rstrip() + "\n", tuple(assets), len(units)


def _render_docx_units(units: list[_DocxUnit]) -> list[str]:
    """Associate captions with adjacent figures/tables before writing Markdown."""

    blocks: list[str] = []
    consumed: set[int] = set()
    figure_index = 0
    for index, unit in enumerate(units):
        if index in consumed:
            continue
        if unit.kind in {"caption", "paragraph"} and index + 1 < len(units):
            following = units[index + 1]
            expected = (
                "figure-caption"
                if following.kind == "media"
                else "table-caption"
                if following.kind == "table"
                else None
            )
            if expected is not None and _unit_caption_role(unit, expected) is not None:
                continue
        pair_index: int | None = None
        if unit.kind in {"media", "table"}:
            for candidate in (index - 1, index + 1):
                if not 0 <= candidate < len(units) or candidate in consumed:
                    continue
                expected = "figure-caption" if unit.kind == "media" else "table-caption"
                if _unit_caption_role(units[candidate], expected) is not None:
                    pair_index = candidate
                    break
        if unit.kind == "media":
            figure_index += 1
            locator = f"figure:{figure_index}"
        else:
            locator = unit.locator
        selected = [unit]
        if pair_index is not None:
            consumed.add(pair_index)
            caption = units[pair_index]
            role = "figure-caption" if unit.kind == "media" else "table-caption"
            caption = _DocxUnit(caption.kind, caption.locator, caption.markdown, role)
            selected = [caption, unit] if pair_index < index else [unit, caption]
        rendered = [f"<!-- atomdocs-source: {locator} -->"]
        for selected_index, item in enumerate(selected, 1):
            if item.role:
                rendered.append(
                    f"<!-- atomdocs: id=source-{item.kind}-{index + 1:03d}-{selected_index:02d} "
                    f"role={item.role} -->"
                )
            rendered.append(item.markdown)
        blocks.append("\n".join(rendered))
    return blocks


def _unit_caption_role(unit: _DocxUnit, expected: str) -> str | None:
    if unit.role in {expected, "source-caption"}:
        return expected
    if unit.kind != "paragraph":
        return None
    inferred = _caption_role_from_text(unit.markdown)
    return expected if inferred == expected else None


def _docx_paragraph_styles(
    archive: zipfile.ZipFile,
) -> dict[str, _DocxParagraphStyle]:
    try:
        root = ElementTree.fromstring(archive.read("word/styles.xml"))
    except (KeyError, ElementTree.ParseError):
        return {}
    result: dict[str, _DocxParagraphStyle] = {}
    for style in root.findall("./w:style", NS):
        if style.get(f"{{{WORD_NS}}}type", "") != "paragraph":
            continue
        style_id = style.get(f"{{{WORD_NS}}}styleId", "")
        if not style_id:
            continue
        name = style.find("./w:name", NS)
        aliases = style.find("./w:aliases", NS)
        based_on = style.find("./w:basedOn", NS)
        outline_level = style.find("./w:pPr/w:outlineLvl", NS)
        result[style_id] = _DocxParagraphStyle(
            name=(
                name.get(f"{{{WORD_NS}}}val", "").strip()
                if name is not None
                else ""
            ),
            aliases=(
                tuple(
                    item.strip()
                    for item in aliases.get(f"{{{WORD_NS}}}val", "").split(",")
                    if item.strip()
                )
                if aliases is not None
                else ()
            ),
            based_on=(
                based_on.get(f"{{{WORD_NS}}}val", "")
                if based_on is not None
                else ""
            ),
            outline_level=_docx_integer_value(outline_level),
        )
    return result


def _docx_heading_level(
    paragraph: ElementTree.Element,
    style_id: str,
    styles: dict[str, _DocxParagraphStyle],
) -> int | None:
    style_chain = _docx_style_chain(style_id, styles)
    style_names = tuple(
        name
        for style in style_chain
        for name in (style.name, *style.aliases)
        if name
    )
    if any(_is_docx_toc_style(name) for name in style_names):
        return None

    direct_outline = paragraph.find("./w:pPr/w:outlineLvl", NS)
    if direct_outline is not None:
        return _markdown_heading_level(_docx_integer_value(direct_outline))

    for style in style_chain:
        if style.outline_level is not None:
            return _markdown_heading_level(style.outline_level)

    for name in (style_id, *style_names):
        match = re.search(r"(?:heading|标题)\s*([1-6])", name, re.I)
        if match:
            return int(match.group(1))
    return None


def _docx_toc_level(
    style_id: str,
    style_chain: tuple[_DocxParagraphStyle, ...],
) -> int | None:
    names = (
        style_id,
        *(
            name
            for style in style_chain
            for name in (style.name, *style.aliases)
            if name
        ),
    )
    for name in names:
        selected = name.strip()
        if re.fullmatch(r"(?:toc\s*heading|目录标题)", selected, re.I):
            return 0
        match = re.fullmatch(r"(?:toc|目录)\s*([1-9])", selected, re.I)
        if match:
            return int(match.group(1))
    return None


def _docx_caption_role(
    text: str,
    style_id: str,
    style_chain: tuple[_DocxParagraphStyle, ...],
) -> str | None:
    names = (
        style_id,
        *(
            name
            for style in style_chain
            for name in (style.name, *style.aliases)
            if name
        ),
    )
    if not any(re.search(r"(?:caption|题注|图表题)", name, re.I) for name in names):
        return None
    return _caption_role_from_text(text) or "source-caption"


def _caption_role_from_text(text: str) -> str | None:
    if re.match(r"^\s*(?:表|table)\s*[A-Za-z0-9一二三四五六七八九十.-]*", text, re.I):
        return "table-caption"
    if re.match(r"^\s*(?:图|figure|fig\.)\s*[A-Za-z0-9一二三四五六七八九十.-]*", text, re.I):
        return "figure-caption"
    return None


def _docx_image_alt(paragraph: ElementTree.Element, index: int) -> str:
    for element in paragraph.iter():
        if element.tag.rsplit("}", 1)[-1] != "docPr":
            continue
        for attribute in ("descr", "title", "name"):
            value = element.get(attribute, "").strip()
            if value:
                return value
    return f"图 {index}"


def _docx_style_chain(
    style_id: str,
    styles: dict[str, _DocxParagraphStyle],
) -> tuple[_DocxParagraphStyle, ...]:
    result: list[_DocxParagraphStyle] = []
    seen: set[str] = set()
    current = style_id
    while current and current not in seen:
        seen.add(current)
        style = styles.get(current)
        if style is None:
            break
        result.append(style)
        current = style.based_on
    return tuple(result)


def _docx_integer_value(element: ElementTree.Element | None) -> int | None:
    if element is None:
        return None
    try:
        return int(element.get(f"{{{WORD_NS}}}val", ""))
    except ValueError:
        return None


def _markdown_heading_level(outline_level: int | None) -> int | None:
    if outline_level is None or not 0 <= outline_level <= 5:
        return None
    return outline_level + 1


def _is_docx_toc_style(name: str) -> bool:
    return bool(re.fullmatch(r"(?:toc|目录)\s*[0-9]+", name.strip(), re.I))


def _docx_relationships(archive: zipfile.ZipFile) -> dict[str, str]:
    try:
        root = ElementTree.fromstring(
            archive.read("word/_rels/document.xml.rels")
        )
    except (KeyError, ElementTree.ParseError):
        return {}
    result: dict[str, str] = {}
    for item in root:
        relationship_id = item.get("Id", "")
        target = item.get("Target", "")
        if relationship_id and target and "://" not in target:
            result[relationship_id] = target
    return result


def _materialize_pdf(
    payload: bytes,
    assets_dir: Path,
) -> tuple[str, tuple[MaterialAsset, ...], int]:
    try:
        reader = PdfReader(io.BytesIO(payload))
    except Exception as exc:
        raise IngestionError(f"Cannot read PDF material: {exc}") from exc
    page_texts: list[str] = []
    assets: list[MaterialAsset] = []
    for page in reader.pages:
        page_texts.append(page.extract_text() or "")
        try:
            images = tuple(page.images)
        except Exception:
            images = ()
        for image in images:
            figure_index = len(assets) + 1
            suffix = Path(getattr(image, "name", "")).suffix
            asset = _write_asset(
                assets_dir,
                image.data,
                suffix=suffix,
                source_locator=f"figure:{figure_index}",
                index=figure_index,
            )
            assets.append(asset)
    fragments = _pdf_semantic_fragments(page_texts)
    blocks = [
        f"<!-- atomdocs-source: paragraph:{index} -->\n"
        f"<!-- atomdocs: id=source-paragraph-{index:03d} role=source-paragraph -->\n"
        f"{fragment}"
        for index, fragment in enumerate(fragments, 1)
    ]
    blocks.extend(
        f"<!-- atomdocs-source: {asset.source_locator} -->\n"
        f"<!-- atomdocs: id=source-figure-{index:03d} role=source-figure -->\n"
        f"![图 {index}](assets/{Path(asset.path).name})"
        for index, asset in enumerate(assets, 1)
    )
    markdown = "\n\n".join(blocks).rstrip()
    return (
        f"{markdown}\n" if markdown else "",
        tuple(assets),
        len(blocks),
    )


def _pdf_semantic_fragments(page_texts: list[str]) -> tuple[str, ...]:
    """Remove physical-page artifacts and return continuous prose fragments."""

    pages = [
        [line.strip() for line in text.replace("\r\n", "\n").replace("\r", "\n").splitlines()]
        for text in page_texts
    ]
    nonempty_pages = [page for page in pages if any(page)]
    marginal_counts: dict[str, int] = {}
    for page in nonempty_pages:
        visible = [line for line in page if line]
        candidates = {
            _pdf_line_key(line)
            for line in (*visible[:2], *visible[-2:])
            if line
        }
        for candidate in candidates:
            marginal_counts[candidate] = marginal_counts.get(candidate, 0) + 1
    repeated_marginals = {
        line
        for line, count in marginal_counts.items()
        if count >= 2 and count * 2 >= len(nonempty_pages)
    }

    cleaned_pages: list[str] = []
    for page in pages:
        visible_indices = [index for index, line in enumerate(page) if line]
        marginal_indices = set((*visible_indices[:2], *visible_indices[-2:]))
        cleaned_lines = [
            line
            for index, line in enumerate(page)
            if not (
                index in marginal_indices
                and (
                    _pdf_line_key(line) in repeated_marginals
                    or _looks_like_pdf_page_marker(line)
                )
            )
        ]
        cleaned_pages.append("\n".join(cleaned_lines).strip())

    continuous_text = "\n".join(text for text in cleaned_pages if text)
    fragments = []
    for block in re.split(r"\n\s*\n", continuous_text):
        joined = _join_pdf_lines(block.splitlines())
        if joined:
            fragments.append(joined)
    return tuple(fragments)


def _pdf_line_key(line: str) -> str:
    return re.sub(r"\s+", " ", line).strip().casefold()


def _looks_like_pdf_page_marker(line: str) -> bool:
    selected = _pdf_line_key(line)
    return bool(
        re.fullmatch(
            r"(?:page\s*)?(?:\d+|[ivxlcdm]+)(?:\s*(?:/|of)\s*\d+)?(?:\s*页)?",
            selected,
            re.I,
        )
        or re.fullmatch(r"第\s*\d+\s*页", selected)
        or re.fullmatch(r"[-–—]\s*(?:\d+|[ivxlcdm]+)\s*[-–—]", selected, re.I)
    )


def _join_pdf_lines(lines: list[str]) -> str:
    result = ""
    for raw_line in lines:
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        if not result:
            result = line
            continue
        if result.endswith("-") and line[:1].isascii() and line[:1].isalpha():
            result = f"{result[:-1]}{line}"
            continue
        separator = (
            ""
            if re.search(r"[\u3400-\u9fff]$", result)
            or re.match(r"^[\u3400-\u9fff]", line)
            else " "
        )
        result = f"{result}{separator}{line}"
    return result


def _write_asset(
    assets_dir: Path,
    payload: bytes,
    *,
    suffix: str,
    source_locator: str,
    index: int,
) -> MaterialAsset:
    selected_suffix = suffix.casefold() or ".bin"
    if not selected_suffix.startswith("."):
        selected_suffix = f".{selected_suffix}"
    filename = f"image-{index:03d}-{fingerprint_bytes(payload).split(":")[-1][:12]}{selected_suffix}"
    path = assets_dir / filename
    path.write_bytes(payload)
    return MaterialAsset(
        path=f"assets/{filename}",
        media_type=mimetypes.guess_type(filename)[0] or "application/octet-stream",
        fingerprint=fingerprint_bytes(payload),
        source_locator=source_locator,
    )


def _safe_id(value: str) -> str:
    selected = re.sub(r"[^A-Za-z0-9_.-]+", "-", value.strip()).strip("-")
    if not selected or selected in {".", ".."}:
        raise IngestionError("Material id must contain letters, numbers, dots or dashes")
    return selected



def project_material(request: MaterialProjectionRequest) -> None:
    """Project a declared document Source, reusing only intact cached output."""
    project_root = request.project_root
    material_id = request.material_id
    spec = request.specification
    source = request.source
    expected_content = f"materials/{_safe_id(material_id)}/content.md"
    expected_assets = f"materials/{_safe_id(material_id)}/assets"
    if spec.content != expected_content or spec.assets not in (None, expected_assets):
        raise IngestionError(
            f"Document projection {material_id!r} must use "
            f"{expected_content!r} and {expected_assets!r}"
        )
    root = (project_root / "materials" / _safe_id(material_id)).resolve()
    if not root.is_relative_to(project_root.resolve()):
        raise IngestionError("Material path escapes the Project")
    try:
        previous = json.loads((root / "material.json").read_text())
        reusable = (
            previous["extraction_status"] == "extracted"
            and previous["source_fingerprint"] == source.fingerprint
            and previous["content_fingerprint"] == fingerprint_bytes((root / "content.md").read_bytes())
            and all(
                (root / asset["path"]).resolve().is_relative_to(root)
                and fingerprint_bytes((root / asset["path"]).read_bytes()) == asset["fingerprint"]
                for asset in previous["extracted_assets"]
            )
        )
    except (OSError, ValueError, KeyError, TypeError):
        reusable = False
    if reusable:
        return
    result = materialize_source(
        project_root, dataset_id=spec.dataset, source=source,
        material_id=material_id, title=spec.title,
    )
    if result.extraction_status != "extracted":
        raise IngestionError(
            f"{material_id}: {result.diagnostic or result.extraction_status}"
        )
