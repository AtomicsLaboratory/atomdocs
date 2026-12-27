"""Load governed Material fragments and apply source projections."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

from atomdocs.content_input import parse_input
from atomdocs.content_models import (
    Block,
    MaterialOrigin,
    MaterialTableCell,
    MaterialTarget,
    MaterialTextSpan,
    Resource,
    TransclusionValue,
)
from atomdocs.content_resources import _resolve_resource
from atomdocs.contracts import ContentSpec
from atomdocs.errors import ContentError
from atomdocs.fingerprints import fingerprint_bytes, fingerprint_value


SOURCE_LOCATOR_ANNOTATION = re.compile(
    r"^\s*<!--\s*atomdocs-source:\s*(?P<locator>[^>]+?)\s*-->\s*$",
    re.MULTILINE,
)
def load_material_transclusions(
    spec: ContentSpec,
    project_root: Path,
    source_fingerprints: dict[tuple[str, str], str],
) -> dict[str, TransclusionValue]:
    """Compile governed Material Markdown into stable, read-only Fragments."""

    values: dict[str, TransclusionValue] = {}
    root = project_root.resolve()
    for material_id, material in sorted(spec.materials.items()):
        path = (root / material.content).resolve()
        try:
            path.relative_to(root)
        except ValueError as exc:
            raise ContentError(
                f"[QG-CONTENT-SOURCE-REFERENCE] Material {material_id!r} "
                "content escapes Project"
            ) from exc
        if not path.is_file():
            raise ContentError(
                f"[QG-CONTENT-SOURCE-REFERENCE] Material {material_id!r} "
                f"content not found: {material.content}"
            )
        source_fingerprint = (
            source_fingerprints.get((material.dataset, material.source))
            if material.dataset is not None and material.source is not None
            else fingerprint_bytes(path.read_bytes())
        )
        if source_fingerprint is None:
            raise ContentError(
                f"[QG-CONTENT-SOURCE-REFERENCE] Material {material_id!r} "
                "references an unavailable Source"
            )
        source = path.read_text(encoding="utf-8")
        for locator, fragment_source in _material_fragment_chunks(source):
            inputs = tuple(parse_input(fragment_source))
            if not inputs:
                continue
            kind_counts: dict[str, int] = {}
            for input_ in inputs:
                kind_counts[input_.kind] = kind_counts.get(input_.kind, 0) + 1
                fragment_id = (
                    locator
                    if len(inputs) == 1
                    else (
                        f"{locator}/{input_.kind}:"
                        f"{kind_counts[input_.kind]}"
                    )
                )
                target = MaterialTarget(material_id, fragment_id)
                if input_.kind == "transclusion":
                    raise ContentError(
                        "[QG-CONTENT-SOURCE-REFERENCE] Material Fragments "
                        "cannot contain transclusions"
                    )
                resource: Resource | None = None
                resource_id: str | None = None
                if input_.kind == "media":
                    resource_id = f"resource:{target.canonical}"
                    reference = (
                        Path(material.content).parent / input_.resource_ref
                    ).as_posix()
                    resource = _resolve_resource(
                        resource_id,
                        reference,
                        project_root,
                    )
                block = Block(
                    id=target.canonical,
                    definition_id=target.canonical,
                    kind=input_.kind,
                    parent_id=None,
                    order=0,
                    role=input_.role or "source-quote",
                    text=input_.text,
                    language=input_.language,
                    depth=input_.source_level if input_.kind == "heading" else 0,
                    items=input_.items,
                    rows=input_.rows,
                    alt_text=input_.alt_text,
                    resource_id=resource_id,
                )
                content_fingerprint = fingerprint_value(
                    {
                        "kind": block.kind,
                        "text": block.text,
                        "language": block.language,
                        "depth": block.depth,
                        "items": block.items,
                        "rows": block.rows,
                        "alt_text": block.alt_text,
                        "resource": (
                            resource.fingerprint if resource is not None else None
                        ),
                    }
                )
                origin_fingerprint = fingerprint_value(
                    {
                        "material_id": material_id,
                        "fragment_id": fragment_id,
                        "source_locator": locator,
                        "source_fingerprint": source_fingerprint,
                        "content_fingerprint": content_fingerprint,
                    }
                )
                origin = MaterialOrigin(
                    material_id=material_id,
                    fragment_id=fragment_id,
                    source_locator=locator,
                    source_fingerprint=source_fingerprint,
                    content_fingerprint=content_fingerprint,
                    fingerprint=origin_fingerprint,
                )
                if target.canonical in values:
                    raise ContentError(
                        "[QG-CONTENT-SOURCE-REFERENCE] duplicate Material "
                        f"Fragment target {target.canonical!r}"
                    )
                values[target.canonical] = TransclusionValue(
                    target=target,
                    block=block,
                    content_fingerprint=content_fingerprint,
                    resource=resource,
                    origin=origin,
                )
    return values


def _material_fragment_chunks(source: str) -> tuple[tuple[str, str], ...]:
    matches = tuple(SOURCE_LOCATOR_ANNOTATION.finditer(source))
    if not matches:
        return (("document", source),) if source.strip() else ()
    chunks: list[tuple[str, str]] = []
    prefix = source[: matches[0].start()]
    if prefix.strip():
        chunks.append(("document", prefix))
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(source)
        locator = match.group("locator").strip()
        fragment_source = source[start:end]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]*", locator):
            raise ContentError(
                "[QG-CONTENT-SOURCE-REFERENCE] invalid Material Source "
                f"locator {locator!r}"
            )
        if fragment_source.strip():
            chunks.append((locator, fragment_source))
    return tuple(chunks)



def project_material_transclusion(
    target: MaterialTarget,
    source: TransclusionValue,
) -> TransclusionValue:
    """Apply a governed, range-checked projection to one Material Fragment."""

    projection = target.projection
    if projection is None:
        return source
    block = source.block
    if isinstance(projection, MaterialTextSpan):
        if block.kind not in {"heading", "paragraph", "code"}:
            raise ContentError(
                "[QG-CONTENT-SOURCE-REFERENCE] Text Span requires a textual "
                f"Material Fragment, got {block.kind!r} for {target.canonical!r}"
            )
        if projection.end > len(block.text):
            raise ContentError(
                "[QG-CONTENT-SOURCE-REFERENCE] Text Span exceeds Material "
                f"Fragment length for {target.canonical!r}"
            )
        projected = replace(block, text=block.text[projection.start : projection.end])
    elif isinstance(projection, MaterialTableCell):
        if block.kind != "table":
            raise ContentError(
                "[QG-CONTENT-SOURCE-REFERENCE] Table Cell requires a table "
                f"Material Fragment, got {block.kind!r} for {target.canonical!r}"
            )
        if projection.row >= len(block.rows):
            raise ContentError(
                "[QG-CONTENT-SOURCE-REFERENCE] Table Cell row exceeds Material "
                f"Fragment bounds for {target.canonical!r}"
            )
        row = block.rows[projection.row]
        if projection.column >= len(row):
            raise ContentError(
                "[QG-CONTENT-SOURCE-REFERENCE] Table Cell column exceeds Material "
                f"Fragment bounds for {target.canonical!r}"
            )
        projected = replace(
            block,
            kind="paragraph",
            text=row[projection.column],
            rows=(),
            role=block.role or "source-quote",
        )
    else:  # pragma: no cover - the union is exhaustive
        raise AssertionError(f"Unsupported Material projection: {projection!r}")
    content_fingerprint = fingerprint_value(
        {
            "target": target.canonical,
            "kind": projected.kind,
            "text": projected.text,
            "language": projected.language,
            "depth": projected.depth,
            "items": projected.items,
            "rows": projected.rows,
            "alt_text": projected.alt_text,
        }
    )
    origin = source.origin
    if not isinstance(origin, MaterialOrigin):
        raise ContentError(
            "[QG-CONTENT-SOURCE-REFERENCE] projected Material Fragment has no "
            f"Material lineage: {target.canonical!r}"
        )
    projected_origin = replace(
        origin,
        content_fingerprint=content_fingerprint,
        fingerprint=fingerprint_value(
            {
                "material_id": origin.material_id,
                "fragment_id": origin.fragment_id,
                "projection": projection.canonical,
                "source_locator": origin.source_locator,
                "source_fingerprint": origin.source_fingerprint,
                "content_fingerprint": content_fingerprint,
            }
        ),
        projection=projection.canonical,
    )
    return TransclusionValue(
        target=target,
        block=projected,
        content_fingerprint=content_fingerprint,
        origin=projected_origin,
    )
