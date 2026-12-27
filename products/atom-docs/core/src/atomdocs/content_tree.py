"""Edit and render source-level Content Block Trees."""

from __future__ import annotations

import json
from difflib import SequenceMatcher
from typing import Any

from atomdocs.content_generation import _generation_document
from atomdocs.content_input import parse_input
from atomdocs.content_models import Template, _InputBlock, parse_transclusion_target
from atomdocs.errors import ContentError
from atomdocs.fingerprints import fingerprint_text


def template_tree_document(template: Template) -> dict[str, Any]:
    """Return a source-level Block Tree document suitable for Studio editing."""

    blocks: list[dict[str, Any]] = []
    for definition in template.graph.nodes:
        if definition.kind == "document":
            continue
        if definition.kind == "transclusion":
            content = ""
        elif definition.kind in {"heading", "paragraph", "code"}:
            content = definition.text
        elif definition.kind in {"unordered_list", "ordered_list"}:
            content = "\n".join(definition.items)
        elif definition.kind == "table":
            content = "\n".join("|".join(row) for row in definition.rows)
        else:
            content = definition.alt_text
        mode = (
            "transcluded"
            if definition.transclusion is not None
            else "generated"
            if definition.generation is not None
            else "parametric"
            if definition.slot_ids
            else "fixed"
        )
        blocks.append(
            {
                "id": definition.id,
                "parent_id": definition.parent_id or "document",
                "kind": definition.kind,
                "role": definition.role,
                "mode": mode,
                "content": content,
                **(
                    {"target": definition.transclusion.canonical}
                    if definition.transclusion is not None
                    else {}
                ),
                **(
                    {"language": definition.language}
                    if definition.kind == "code" and definition.language
                    else {}
                ),
                **(
                    {"generation": _generation_document(definition.generation)}
                    if definition.generation is not None
                    else {}
                ),
                **(
                    {"resource_ref": definition.resource_ref}
                    if definition.resource_ref
                    else {}
                ),
            }
        )
    return {
        "schema_version": "1",
        "template_id": template.id,
        "blocks": blocks,
    }


def render_block_tree_markdown(document: dict[str, Any]) -> str:
    """Render a source-level Block Tree as author-facing Markdown."""

    raw_blocks = document.get("blocks")
    if not isinstance(raw_blocks, list):
        raise ContentError("[QG-CONTENT-GRAPH] Block Tree must define Blocks")
    blocks = [item for item in raw_blocks if isinstance(item, dict)]
    by_id = {str(item.get("id", "")): item for item in blocks}
    rendered = []
    open_key: str | None = None
    open_segment: str | None = None
    for block in blocks:
        group_key, explicit_segment = _block_generation_group(block)
        if group_key != open_key:
            if open_segment is not None:
                rendered.append(_segment_end_anchor(open_segment))
            open_segment = (
                explicit_segment or str(block.get("id", ""))
                if group_key is not None
                else None
            )
            open_key = group_key
            if open_segment is not None:
                rendered.append(_segment_start_anchor(open_segment))
        source = _render_tree_source_block(block, by_id)
        if source:
            rendered.append(source)
    if open_segment is not None:
        rendered.append(_segment_end_anchor(open_segment))
    return "\n\n".join(rendered).rstrip() + "\n"


def update_block_tree_from_markdown(
    document: dict[str, Any],
    source: str,
    segment_registry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reconcile edited Markdown with a Block Tree while preserving identities."""

    if any(delimiter in source for delimiter in ("{{", "}}", "{%", "%}", "{#", "#}")):
        raise ContentError(
            "[QG-CONTENT-TEMPLATE] Markdown source contains unsupported "
            "interpolation syntax; use Wiki Links or Reverse Wiki Links"
        )
    inputs = parse_input(source)
    raw_blocks = document.get("blocks")
    if not isinstance(raw_blocks, list):
        raise ContentError("[QG-CONTENT-GRAPH] Block Tree must define Blocks")
    existing = [dict(item) for item in raw_blocks if isinstance(item, dict)]
    by_id = {str(item.get("id", "")): item for item in existing}
    old_sources = [_render_tree_source_block(item, by_id) for item in existing]
    new_sources = [_render_input_source_block(item) for item in inputs]
    matches: dict[int, int] = {}
    matcher = SequenceMatcher(None, old_sources, new_sources, autojunk=False)
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(old_end - old_start):
                matches[new_start + offset] = old_start + offset
        elif tag == "replace":
            for offset in range(min(old_end - old_start, new_end - new_start)):
                matches[new_start + offset] = old_start + offset

    segment_block_ids: dict[str, list[str]] = {}
    if isinstance(segment_registry, dict):
        for segment_id, entry in segment_registry.items():
            ids = entry.get("block_ids") if isinstance(entry, dict) else None
            if isinstance(ids, list):
                segment_block_ids[str(segment_id)] = [str(item) for item in ids if item]

    used_ids = {str(item.get("id", "")) for item in existing}
    segment_position: dict[str, int] = {}
    heading_stack: list[tuple[int, str]] = []
    blocks: list[dict[str, Any]] = []
    for index, parsed in enumerate(inputs):
        previous = existing[matches[index]] if index in matches else None
        block_id = _restored_block_id(
            parsed,
            segment_block_ids,
            segment_position,
            used_ids,
            previous,
            new_sources[index],
        )
        used_ids.add(block_id)
        kind = parsed.kind
        if kind == "heading":
            while heading_stack and heading_stack[-1][0] >= parsed.source_level:
                heading_stack.pop()
            parent_id = heading_stack[-1][1] if heading_stack else "document"
            heading_stack.append((parsed.source_level, block_id))
        else:
            parent_id = heading_stack[-1][1] if heading_stack else "document"
        item = dict(previous) if previous is not None else {}
        item.update(
            {
                "id": block_id,
                "parent_id": parent_id,
                "kind": kind,
                "role": (
                    previous.get("role")
                    if previous is not None
                    else _default_block_role(kind, parsed.source_level)
                ),
                "mode": (
                    "transcluded"
                    if parsed.transclusion is not None
                    else previous.get("mode", "auto")
                    if previous is not None
                    else "auto"
                ),
                "content": _input_block_content(parsed),
                **(
                    {"language": parsed.language}
                    if parsed.kind == "code" and parsed.language
                    else {}
                ),
            }
        )
        if kind != "code":
            item.pop("language", None)
        if kind == "media":
            item["resource_ref"] = parsed.resource_ref
        else:
            item.pop("resource_ref", None)
        if parsed.transclusion is not None:
            item["target"] = parsed.transclusion.canonical
        else:
            item.pop("target", None)
        if previous is not None and str(previous.get("kind")) != kind:
            item.pop("generation", None)
            item["mode"] = (
                "transcluded" if parsed.transclusion is not None else "auto"
            )
        blocks.append(item)
    return {
        **dict(document),
        "schema_version": "1",
        "blocks": blocks,
    }


def _render_tree_source_block(
    block: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
) -> str:
    kind = str(block.get("kind", "paragraph"))
    content = str(block.get("content", ""))
    if kind == "transclusion":
        target = parse_transclusion_target(str(block.get("target", "")))
        return f"![[{target.canonical}]]"
    if kind == "heading":
        level = min(_tree_heading_level(block, by_id), 6)
        return f"{'#' * level} {content}".rstrip()
    if kind == "code":
        language = str(block.get("language", "")).strip()
        return f"```{language}\n{content}\n```"
    if kind == "unordered_list":
        return "\n".join(f"- {line}" for line in content.splitlines() if line.strip())
    if kind == "ordered_list":
        return "\n".join(
            f"{index}. {line}"
            for index, line in enumerate(
                (line for line in content.splitlines() if line.strip()),
                1,
            )
        )
    if kind == "table":
        rows = [
            [cell.strip() for cell in line.split("|")]
            for line in content.splitlines()
            if line.strip()
        ]
        if not rows:
            return ""
        header = f"| {' | '.join(rows[0])} |"
        divider = f"| {' | '.join('---' for _ in rows[0])} |"
        body = [f"| {' | '.join(row)} |" for row in rows[1:]]
        return "\n".join([header, divider, *body])
    if kind == "media":
        return f"![{content}]({str(block.get('resource_ref', ''))})"
    return content


def _render_input_source_block(block: _InputBlock) -> str:
    if block.kind == "transclusion":
        if block.transclusion is None:
            raise ContentError(
                "[QG-CONTENT-TRANSCLUSION] transclusion input has no target"
            )
        return f"![[{block.transclusion.canonical}]]"
    if block.kind == "heading":
        return f"{'#' * block.source_level} {block.text}".rstrip()
    if block.kind == "code":
        return f"```{block.language}\n{block.text}\n```"
    if block.kind == "unordered_list":
        return "\n".join(f"- {item}" for item in block.items)
    if block.kind == "ordered_list":
        return "\n".join(f"{index}. {item}" for index, item in enumerate(block.items, 1))
    if block.kind == "table":
        if not block.rows:
            return ""
        header = f"| {' | '.join(block.rows[0])} |"
        divider = f"| {' | '.join('---' for _ in block.rows[0])} |"
        body = [f"| {' | '.join(row)} |" for row in block.rows[1:]]
        return "\n".join([header, divider, *body])
    if block.kind == "media":
        return f"![{block.alt_text}]({block.resource_ref})"
    return block.text


def _input_block_content(block: _InputBlock) -> str:
    if block.kind == "transclusion":
        return ""
    if block.kind in {"heading", "paragraph", "code"}:
        return block.text
    if block.kind in {"unordered_list", "ordered_list"}:
        return "\n".join(block.items)
    if block.kind == "table":
        return "\n".join("|".join(row) for row in block.rows)
    return block.alt_text


def _tree_heading_level(
    block: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
) -> int:
    level = 1
    parent_id = str(block.get("parent_id", "document"))
    seen: set[str] = set()
    while parent_id != "document" and parent_id in by_id and parent_id not in seen:
        seen.add(parent_id)
        parent = by_id[parent_id]
        if parent.get("kind") == "heading":
            level += 1
        parent_id = str(parent.get("parent_id", "document"))
    return level


def _new_markdown_block_id(source: str, used_ids: set[str]) -> str:
    digest = fingerprint_text(source).removeprefix("sha256:")[:12]
    candidate = f"block-{digest}"
    suffix = 2
    while candidate in used_ids:
        candidate = f"block-{digest}-{suffix}"
        suffix += 1
    return candidate


def _default_block_role(kind: str, heading_level: int) -> str | None:
    if kind == "heading":
        return "chapter-heading" if heading_level == 1 else "section-heading"
    if kind in {"unordered_list", "ordered_list"}:
        return "list"
    if kind == "transclusion":
        return None
    return kind


def _block_generation_group(block: dict[str, Any]) -> tuple[str, str] | tuple[None, None]:
    """Return (group key, explicit segment id) for a generated block.

    Blocks sharing a generation declaration (generator, instruction, scope and
    output kind) form one region; an explicit ``segment_id`` in the declaration
    overrides the shared identity with a stable segment id.
    """
    if str(block.get("mode", "")) != "generated":
        return None, None
    generation = block.get("generation")
    if isinstance(generation, dict):
        segment_id = generation.get("segment_id")
        if isinstance(segment_id, str) and segment_id:
            return f"seg:{segment_id}", segment_id
        declaration = json.dumps(
            {
                key: generation.get(key)
                for key in ("generator", "instruction", "scope", "output_kind")
            },
            sort_keys=True,
        )
        return f"decl:{fingerprint_text(declaration)}", None
    return f"decl:bare", None


def _segment_start_anchor(segment_id: str) -> str:
    return f"<!-- @gen:{segment_id}:start -->"


def _segment_end_anchor(segment_id: str) -> str:
    return f"<!-- @gen:{segment_id}:end -->"


def _restored_block_id(
    parsed: _InputBlock,
    segment_block_ids: dict[str, list[str]],
    segment_position: dict[str, int],
    used_ids: set[str],
    previous: dict[str, Any] | None,
    source: str,
) -> str:
    segment_id = parsed.segment_id
    if segment_id is not None:
        position = segment_position.get(segment_id, 0)
        segment_position[segment_id] = position + 1
        reserved: str | None = None
        block_ids = segment_block_ids.get(segment_id)
        if block_ids is not None and position < len(block_ids):
            reserved = block_ids[position]
        elif position == 0:
            reserved = segment_id
        if reserved is not None and reserved != "document":
            return reserved
    if previous is not None:
        return str(previous.get("id", ""))
    return _new_markdown_block_id(source, used_ids)
