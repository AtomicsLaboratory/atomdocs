"""Resolve authored semantic references against bound Data objects."""

from __future__ import annotations

import re
from typing import Any, Callable

from atomdocs.content_models import SlotBinding
from atomdocs.content_references import ReferenceResolution, parse_inline_references
from atomdocs.data_models import Object
from atomdocs.errors import ContentError
from atomdocs.fingerprints import fingerprint_text, fingerprint_value


def _context_reference_resolver(
    context: dict[str, Any],
    bindings: dict[str, SlotBinding] | None = None,
    objects: dict[str, Object] | None = None,
    reference_targets: dict[str, ReferenceResolution] | None = None,
) -> Callable[[str], Any]:
    def resolve(target: str) -> Any:
        explicit = (reference_targets or {}).get(target)
        if explicit is not None:
            return explicit
        segments = target.split(".")
        root = segments[0]
        if root not in context:
            # A normal Wiki Link may point to a document identity rather than a
            # structured Content Slot. In that case its canonical target is its
            # visible value.
            return ReferenceResolution(
                value=target,
                kind="document",
                id=target,
                fingerprint=fingerprint_text(target),
            )
        binding = (bindings or {}).get(root)
        object_ = (
            (objects or {}).get(binding.provider_id)
            if binding is not None and binding.provider_kind == "object"
            else None
        )
        if (
            object_ is not None
            and binding is not None
            and binding.property_id is not None
            and len(segments) == 1
        ):
            property_ = object_.property(binding.field_id or "")
            return ReferenceResolution(
                value=context[root],
                kind="property",
                id=property_.id,
                fingerprint=property_.fingerprint,
                lineage=(
                    ("class_id", property_.class_id),
                    ("field_id", property_.field_id),
                    ("field_fingerprint", property_.field.fingerprint),
                    ("object_id", property_.object_id),
                    ("record_id", property_.record_id),
                    ("connector_run_id", property_.connector_run_id or ""),
                    ("source_refs", ",".join(property_.source_refs)),
                    ("source_locators", ",".join(property_.source_locators)),
                    (
                        "source_fingerprints",
                        ",".join(
                            f"{source_id}={fingerprint}"
                            for source_id, fingerprint
                            in property_.source_fingerprints
                        ),
                    ),
                ),
            )
        if object_ is not None and len(segments) == 1:
            return ReferenceResolution(
                value=object_.as_context(),
                kind="object",
                id=f"object:{object_.id}",
                fingerprint=object_.fingerprint,
                lineage=(
                    ("class_id", object_.class_.id),
                    ("object_id", object_.id),
                    ("record_id", object_.record_id),
                    ("connector_run_id", object_.connector_run_id or ""),
                    ("source_refs", ",".join(object_.source_refs)),
                    ("source_locators", ",".join(object_.source_locators)),
                ),
            )
        property_ = (
            object_.property(segments[1])
            if object_ is not None and len(segments) > 1
            else None
        )
        value: Any = context[root]
        for segment in segments[1:]:
            try:
                if isinstance(value, dict):
                    value = value[segment]
                elif isinstance(value, (list, tuple)) and segment.isdecimal():
                    value = value[int(segment)]
                else:
                    value = getattr(value, segment)
            except (AttributeError, IndexError, KeyError, TypeError) as exc:
                raise ContentError(
                    "[QG-CONTENT-REFERENCE] structured target "
                    f"{target!r} cannot be resolved"
                ) from exc
        if property_ is None:
            return value
        lineage = (
            ("class_id", property_.class_id),
            ("field_id", property_.field_id),
            ("field_fingerprint", property_.field.fingerprint),
            ("object_id", property_.object_id),
            ("record_id", property_.record_id),
            ("connector_run_id", property_.connector_run_id or ""),
            ("source_refs", ",".join(property_.source_refs)),
            ("source_locators", ",".join(property_.source_locators)),
            (
                "source_fingerprints",
                ",".join(
                    f"{source_id}={fingerprint}"
                    for source_id, fingerprint in property_.source_fingerprints
                ),
            ),
        )
        if len(segments) == 2:
            return ReferenceResolution(
                value=value,
                kind="property",
                id=property_.id,
                fingerprint=property_.fingerprint,
                lineage=lineage,
            )
        return ReferenceResolution(
            value=value,
            kind="projection",
            id=target,
            fingerprint=fingerprint_value(
                {
                    "property": property_.fingerprint,
                    "path": segments[2:],
                    "value": repr(value),
                }
            ),
            lineage=lineage,
        )

    return resolve


def _reference_slot_ids(
    *sources: str,
    declared_slots: set[str] | None = None,
) -> set[str]:
    """Return structured Slot roots named by inline reference targets."""

    slots: set[str] = set()
    for source in sources:
        parsed = parse_inline_references(source)
        for reference in parsed.references:
            root, separator, _ = reference.target.partition(".")
            if (
                re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", root)
                and (separator or root in (declared_slots or set()))
            ):
                slots.add(root)
    return slots
