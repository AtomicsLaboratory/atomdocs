"""Load and parse authored Markdown into source-level Content blocks."""

from __future__ import annotations

import re
from pathlib import Path

from atomdocs.content_models import _InputBlock, parse_transclusion_target
from atomdocs.content_reference_binding import _reference_slot_ids
from atomdocs.errors import ContentError


HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
UNORDERED = re.compile(r"^\s*[-*+]\s+(.+?)\s*$")
ORDERED = re.compile(r"^\s*\d+[.)]\s+(.+?)\s*$")
TABLE_DIVIDER_CELL = re.compile(r"^:?-{3,}:?$")
MEDIA = re.compile(r"^!\[(?P<alt>.*?)\]\((?P<resource>.+?)\)\s*$")
BLOCK_TRANSCLUSION = re.compile(
    r"^\s*!\[\[(?P<target>(?:block|material):.+)\]\]\s*$"
)
CODE_FENCE = re.compile(r"^\s*```(?P<language>[A-Za-z0-9_.+-]*)\s*$")
BLOCK_ANNOTATION = re.compile(
    r"^\s*<!--\s*atomdocs:\s*id=(?P<id>[A-Za-z0-9_.-]+)"
    r"(?:\s+role=(?P<role>[A-Za-z0-9_.-]+))?"
    r"\s*-->\s*$"
)
GEN_SEGMENT_ANCHOR = re.compile(
    r"^\s*<!--\s*@gen:(?P<id>[A-Za-z0-9_.-]+):(?P<edge>start|end)\s*-->\s*$"
)


def input_slots(
    block: _InputBlock,
    *,
    declared_slots: set[str],
) -> set[str]:
    if block.kind == "code":
        return set()
    sources = [block.text] if block.text else []
    sources.extend(block.items)
    sources.extend(cell for row in block.rows for cell in row)
    if block.alt_text:
        sources.append(block.alt_text)
    if block.resource_ref:
        sources.append(block.resource_ref)
    return _reference_slot_ids(*sources, declared_slots=declared_slots)


def load_input(
    reference: str,
    project_root: Path,
    plugin_dirs: tuple[Path, ...],
) -> str:
    candidate = resolve_input_path(reference, project_root, plugin_dirs)
    try:
        return candidate.read_text(encoding="utf-8")
    except OSError as exc:
        raise ContentError(
            f"[QG-CONTENT-TEMPLATE] cannot read Template {candidate}: {exc}"
        ) from exc


def resolve_input_path(
    reference: str,
    project_root: Path,
    plugin_dirs: tuple[Path, ...],
) -> Path:
    """Resolve a Content source without parsing or deserializing it."""

    search_dirs = _search_dirs(project_root, plugin_dirs)
    for directory in search_dirs:
        candidate = (directory / reference).resolve()
        try:
            candidate.relative_to(directory)
        except ValueError:
            continue
        if candidate.is_file():
            return candidate
    raise ContentError(
        f"[QG-CONTENT-TEMPLATE] Template {reference!r} not found in "
        f"{[str(item) for item in search_dirs]}"
    )


def parse_input(source: str) -> tuple[_InputBlock, ...]:
    lines = source.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[_InputBlock] = []
    block_ids: set[str] = set()
    paragraph: list[str] = []
    pending_identity: tuple[str, str | None] | None = None
    pending_segment: str | None = None

    def identity() -> tuple[str, str | None]:
        nonlocal pending_identity
        selected = pending_identity or (
            f"block-{len(blocks) + 1:03d}",
            None,
        )
        pending_identity = None
        if selected[0] == "document" or selected[0] in block_ids:
            raise ContentError(
                f"[QG-CONTENT-GRAPH] duplicate or reserved Block id: {selected[0]!r}"
            )
        block_ids.add(selected[0])
        return selected

    def flush_paragraph() -> None:
        if paragraph:
            block_id, role = identity()
            blocks.append(
                _InputBlock(
                    id=block_id,
                    kind="paragraph",
                    role=role,
                    text=" ".join(paragraph),
                    segment_id=pending_segment,
                )
            )
            paragraph.clear()

    index = 0
    while index < len(lines):
        segment_anchor = GEN_SEGMENT_ANCHOR.match(lines[index])
        if segment_anchor:
            flush_paragraph()
            segment_id = segment_anchor.group("id")
            if segment_anchor.group("edge") == "start":
                if pending_segment is not None:
                    raise ContentError(
                        f"[QG-CONTENT-GRAPH] Generated Segment {pending_segment!r} "
                        "has no closing anchor before another start anchor"
                    )
                pending_segment = segment_id
            else:
                if pending_segment is None:
                    raise ContentError(
                        f"[QG-CONTENT-GRAPH] Generated Segment end anchor {segment_id!r} "
                        "has no matching start anchor"
                    )
                if segment_id != pending_segment:
                    raise ContentError(
                        f"[QG-CONTENT-GRAPH] Generated Segment end anchor {segment_id!r} "
                        f"does not match open segment {pending_segment!r}"
                    )
                pending_segment = None
            index += 1
            continue
        annotation = BLOCK_ANNOTATION.match(lines[index])
        if annotation:
            flush_paragraph()
            if pending_identity is not None:
                raise ContentError(
                    "[QG-CONTENT-GRAPH] Block annotation has no following Block"
                )
            pending_identity = (
                annotation.group("id"),
                annotation.group("role"),
            )
            index += 1
            continue
        stripped = lines[index].strip()
        if not stripped:
            flush_paragraph()
            index += 1
            continue
        code_fence = CODE_FENCE.match(lines[index])
        if code_fence:
            flush_paragraph()
            block_id, role = identity()
            index += 1
            content: list[str] = []
            while index < len(lines) and lines[index].strip() != "```":
                content.append(lines[index])
                index += 1
            if index >= len(lines):
                raise ContentError(
                    f"[QG-CONTENT-GRAPH] Code Block {block_id!r} has no closing fence"
                )
            blocks.append(
                _InputBlock(
                    id=block_id,
                    kind="code",
                    role=role,
                    text="\n".join(content),
                    language=code_fence.group("language"),
                    segment_id=pending_segment,
                )
            )
            index += 1
            continue
        transclusion = BLOCK_TRANSCLUSION.match(lines[index])
        if transclusion:
            flush_paragraph()
            block_id, role = identity()
            blocks.append(
                _InputBlock(
                    id=block_id,
                    kind="transclusion",
                    role=role,
                    transclusion=parse_transclusion_target(
                        transclusion.group("target")
                    ),
                    segment_id=pending_segment,
                )
            )
            index += 1
            continue
        if stripped.startswith("![[") and stripped.endswith("]]"):
            raise ContentError(
                "[QG-CONTENT-TRANSCLUSION] Source transclusion must use "
                "'![[block:<draft-id>#<block-id>]]' or "
                "'![[material:<material-id>#<fragment-id>]]' on its own line"
            )
        heading = HEADING.match(lines[index])
        if heading:
            flush_paragraph()
            block_id, role = identity()
            blocks.append(
                _InputBlock(
                    id=block_id,
                    kind="heading",
                    role=role,
                    text=heading.group(2),
                    source_level=len(heading.group(1)),
                    segment_id=pending_segment,
                )
            )
            index += 1
            continue
        media = MEDIA.match(lines[index])
        if media:
            flush_paragraph()
            block_id, role = identity()
            blocks.append(
                _InputBlock(
                    id=block_id,
                    kind="media",
                    role=role,
                    alt_text=media.group("alt"),
                    resource_ref=media.group("resource"),
                    segment_id=pending_segment,
                )
            )
            index += 1
            continue
        if _starts_table(lines, index):
            flush_paragraph()
            block_id, role = identity()
            rows, index = _parse_table(lines, index)
            blocks.append(
                _InputBlock(
                    block_id,
                    "table",
                    role=role,
                    rows=rows,
                    segment_id=pending_segment,
                )
            )
            continue
        unordered = UNORDERED.match(lines[index])
        ordered = ORDERED.match(lines[index])
        if unordered or ordered:
            flush_paragraph()
            pattern = UNORDERED if unordered else ORDERED
            items: list[str] = []
            while index < len(lines):
                match = pattern.match(lines[index])
                if not match:
                    break
                items.append(match.group(1))
                index += 1
            block_id, role = identity()
            blocks.append(
                _InputBlock(
                    block_id,
                    "unordered_list" if unordered else "ordered_list",
                    role=role,
                    items=tuple(items),
                    segment_id=pending_segment,
                )
            )
            continue
        paragraph.append(stripped)
        index += 1
    flush_paragraph()
    if pending_identity is not None:
        raise ContentError("[QG-CONTENT-GRAPH] Block annotation has no following Block")
    if pending_segment is not None:
        raise ContentError(
            f"[QG-CONTENT-GRAPH] Generated Segment {pending_segment!r} "
            "has no closing end anchor"
        )
    if not blocks:
        raise ContentError("[QG-CONTENT-GRAPH] Template must define at least one Block")
    return tuple(blocks)


def _starts_table(lines: list[str], index: int) -> bool:
    return (
        index + 1 < len(lines)
        and "|" in lines[index]
        and _is_table_divider(lines[index + 1])
    )


def _is_table_divider(line: str) -> bool:
    cells = _split_row(line)
    return bool(cells) and all(TABLE_DIVIDER_CELL.fullmatch(cell) for cell in cells)


def _parse_table(
    lines: list[str], index: int
) -> tuple[tuple[tuple[str, ...], ...], int]:
    header = _split_row(lines[index])
    index += 2
    rows = [header]
    while index < len(lines) and "|" in lines[index] and lines[index].strip():
        row = _split_row(lines[index])
        if len(row) != len(header):
            raise ContentError(
                f"[QG-CONTENT-GRAPH] table row has {len(row)} cells; "
                f"expected {len(header)}"
            )
        rows.append(row)
        index += 1
    return tuple(rows), index


def _split_row(line: str) -> tuple[str, ...]:
    value = line.strip()
    if value.startswith("|"):
        value = value[1:]
    if value.endswith("|"):
        value = value[:-1]
    return tuple(cell.strip() for cell in value.split("|"))


def _search_dirs(project_root: Path, plugin_dirs: tuple[Path, ...]) -> tuple[Path, ...]:
    candidates = (project_root, project_root / "templates", *plugin_dirs)
    unique: list[Path] = []
    for candidate in candidates:
        path = Path(candidate).resolve()
        if path.is_dir() and path not in unique:
            unique.append(path)
    return tuple(unique)
