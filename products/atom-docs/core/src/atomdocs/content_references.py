"""Parse and represent semantic references embedded in authored Content text."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Literal

from atomdocs.errors import ContentError, DiagnosticRange


ReferenceKind = Literal["wiki", "reverse-wiki"]
ReferenceTargetKind = Literal[
    "document",
    "domain",
    "class",
    "field",
    "object",
    "property",
    "projection",
]


@dataclass(frozen=True, slots=True)
class Reference:
    """A visible piece of Block text and the semantic object it points to."""

    text: str
    target: str
    kind: ReferenceKind
    path: str
    start: int
    end: int
    target_kind: ReferenceTargetKind | None = None
    target_id: str | None = None
    target_fingerprint: str | None = None
    lineage: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class ReferenceResolution:
    """Resolved semantic target and the value used for visible projection."""

    value: Any
    kind: ReferenceTargetKind
    id: str
    fingerprint: str
    lineage: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class InlineText:
    """Visible text and occurrence-level semantic references parsed from source."""

    text: str
    references: tuple[Reference, ...] = ()


def parse_inline_references(
    source: str,
    *,
    path: str = "text",
    resolve: Callable[[str], Any] | None = None,
) -> InlineText:
    """Parse Wiki Links and Reverse Wiki Links into occurrence-level references.

    Wiki Link:
        [[target]]
        [[target|label]]

    Reverse Wiki Link:
        [[authored text -> target]]
    """

    visible: list[str] = []
    references: list[Reference] = []
    source_offset = 0
    visible_offset = 0

    def fail(code: str, message: str, start: int, end: int) -> None:
        raise ContentError(
            f"[{code}] {message}",
            path=path,
            resource_kind="text",
            range=DiagnosticRange.from_offsets(source, start, end),
            phase="parse-reference",
        )

    while source_offset < len(source):
        opening = source.find("[[", source_offset)
        closing_before_opening = source.find("]]", source_offset)
        if closing_before_opening >= 0 and (
            opening < 0 or closing_before_opening < opening
        ):
            fail(
                "QG-CONTENT-REFERENCE",
                "closing ]] has no matching [[",
                closing_before_opening,
                closing_before_opening + 2,
            )
        if opening < 0:
            remainder = source[source_offset:]
            visible.append(remainder)
            visible_offset += len(remainder)
            break
        prefix = source[source_offset:opening]
        if opening > 0 and source[opening - 1] == "!":
            fail(
                "QG-CONTENT-TRANSCLUSION",
                "Block transclusion must occupy a standalone Block",
                opening - 1,
                opening + 2,
            )
        visible.append(prefix)
        visible_offset += len(prefix)
        closing = source.find("]]", opening + 2)
        if closing < 0:
            fail(
                "QG-CONTENT-REFERENCE",
                "opening [[ has no matching ]]",
                opening,
                len(source),
            )
        body = source[opening + 2 : closing]
        if "[[" in body:
            fail(
                "QG-CONTENT-REFERENCE",
                "inline references cannot be nested",
                opening,
                closing + 2,
            )
        text: str
        target: str
        kind: ReferenceKind
        resolution: ReferenceResolution | Any | None = None
        reverse_delimiter = " -> "
        if reverse_delimiter in body:
            if "|" in body or body.count(reverse_delimiter) != 1:
                fail(
                    "QG-CONTENT-REFERENCE",
                    "ambiguous Reverse Wiki Link",
                    opening,
                    closing + 2,
                )
            text, target = (part.strip() for part in body.split(reverse_delimiter, 1))
            kind = "reverse-wiki"
            if not text:
                fail(
                    "QG-CONTENT-REFERENCE",
                    "Reverse Wiki Link requires display text",
                    opening,
                    closing + 2,
                )
        elif "|" in body:
            if body.count("|") != 1:
                fail(
                    "QG-CONTENT-REFERENCE",
                    "ambiguous Wiki Link",
                    opening,
                    closing + 2,
                )
            target, text = (part.strip() for part in body.split("|", 1))
            kind = "wiki"
            if not text:
                fail(
                    "QG-CONTENT-REFERENCE",
                    "Wiki Link label must not be empty",
                    opening,
                    closing + 2,
                )
        else:
            target = body.strip()
            text = target
            kind = "wiki"
        if not target:
            fail(
                "QG-CONTENT-REFERENCE",
                f"{kind} target must not be empty",
                opening,
                closing + 2,
            )
        if resolve is not None:
            resolution = resolve(target)
        if kind == "wiki" and "|" not in body and resolve is not None:
            selected_value = (
                resolution.value
                if isinstance(resolution, ReferenceResolution)
                else resolution
            )
            text = _reference_display_value(target, selected_value)
        if any(delimiter in text for delimiter in ("{{", "{%", "{#")):
            fail(
                "QG-CONTENT-REFERENCE",
                "display text must be authored text, not unsupported interpolation syntax",
                opening,
                closing + 2,
            )
        start = visible_offset
        visible.append(text)
        visible_offset += len(text)
        references.append(
            Reference(
                text=text,
                target=target,
                kind=kind,
                path=path,
                start=start,
                end=visible_offset,
                target_kind=(
                    resolution.kind
                    if isinstance(resolution, ReferenceResolution)
                    else None
                ),
                target_id=(
                    resolution.id
                    if isinstance(resolution, ReferenceResolution)
                    else None
                ),
                target_fingerprint=(
                    resolution.fingerprint
                    if isinstance(resolution, ReferenceResolution)
                    else None
                ),
                lineage=(
                    resolution.lineage
                    if isinstance(resolution, ReferenceResolution)
                    else ()
                ),
            )
        )
        source_offset = closing + 2
    return InlineText("".join(visible), tuple(references))


def _reference_display_value(target: str, value: Any) -> str:
    if value is None or isinstance(value, (dict, list, tuple, set)):
        raise ContentError(
            "[QG-CONTENT-REFERENCE] Wiki Link "
            f"{target!r} must resolve to a visible scalar value"
        )
    return str(value)
