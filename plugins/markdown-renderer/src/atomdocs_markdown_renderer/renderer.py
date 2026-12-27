"""Markdown Target Syntax implementation."""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from atomdocs import (
    Block,
    PresentationError,
    RenderRequest,
    TargetDocument,
    target_document,
)


@dataclass(frozen=True, slots=True)
class MarkdownRenderer:
    name: str = "markdown"
    version: str = "1.0.0a3"
    target_formats: frozenset[str] = frozenset({"markdown"})
    capabilities: frozenset[str] = frozenset(
        {
            "document",
            "heading",
            "paragraph",
            "code",
            "list",
            "table",
            "media",
            "streaming",
        }
    )

    def render(self, request: RenderRequest) -> TargetDocument:
        payload = b"".join(self.render_stream(request))
        assert request.lowered is not None
        return target_document(
            "markdown",
            "commonmark",
            payload,
            request.lowered.fingerprint,
            request.publication_metadata,
        )

    def render_stream(self, request: RenderRequest) -> Iterator[bytes]:
        """Yield CommonMark chunks in Content reading order."""

        if request.profile.template is not None:
            raise PresentationError("Markdown Profile does not accept a Presentation Template")
        for index, block in enumerate(request.content.blocks):
            prefix = "" if index == 0 else "\n\n"
            yield (prefix + _block(block, request)).encode("utf-8")
        yield b"\n"


def _block(block: Block, request: RenderRequest) -> str:
    assert request.lowered is not None
    lowered = request.lowered.block(block.id)
    physical = lowered.physical_style
    if block.kind == "heading":
        if physical != "atx":
            raise PresentationError(
                f"unsupported Markdown Physical Style {physical!r} for heading"
            )
        return f"{'#' * block.depth} {block.text}"
    if block.kind == "paragraph":
        if physical == "quote":
            return "\n".join(f"> {line}" for line in block.text.splitlines())
        if physical != "plain":
            raise PresentationError(
                f"unsupported Markdown Physical Style {physical!r} for paragraph"
            )
        return block.text
    if block.kind == "code":
        if physical != "fenced":
            raise PresentationError(
                f"unsupported Markdown Physical Style {physical!r} for code"
            )
        return f"```{block.language}\n{block.text}\n```"
    if block.kind == "unordered_list":
        if physical != "dash-list":
            raise PresentationError(
                f"unsupported Markdown Physical Style {physical!r} for unordered list"
            )
        return "\n".join(f"- {item}" for item in block.items)
    if block.kind == "ordered_list":
        if physical != "decimal-list":
            raise PresentationError(
                f"unsupported Markdown Physical Style {physical!r} for ordered list"
            )
        return "\n".join(
            f"{index}. {item}" for index, item in enumerate(block.items, 1)
        )
    if block.kind == "table":
        if physical != "pipe-table":
            raise PresentationError(
                f"unsupported Markdown Physical Style {physical!r} for table"
            )
        if not block.rows:
            raise PresentationError("Markdown table must not be empty")
        header, *body = block.rows
        divider = tuple("---" for _ in header)
        return "\n".join(_row(row) for row in (header, divider, *body))
    if block.kind == "media":
        if physical != "image":
            raise PresentationError(
                f"unsupported Markdown Physical Style {physical!r} for media"
            )
        if block.resource_id is None:
            raise PresentationError(f"Media Block {block.id!r} has no Resource")
        resource = request.content.resource(block.resource_id)
        relative = Path(
            os.path.relpath(resource.path, request.profile.output.parent)
        ).as_posix()
        return f"![{block.alt_text}]({relative})"
    raise PresentationError(f"unsupported Markdown Block kind: {block.kind}")


def _row(row: tuple[str, ...]) -> str:
    return "| " + " | ".join(_cell(value) for value in row) + " |"


def _cell(value: str) -> str:
    return value.replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")
