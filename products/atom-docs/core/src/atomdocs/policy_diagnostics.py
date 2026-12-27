"""Build structured locations, evidence, observations, and traces for Policy."""

from __future__ import annotations

import json
import re
from typing import Any

from atomdocs.data import Instance
from atomdocs.errors import (
    DiagnosticEvidence,
    DiagnosticLocation,
    DiagnosticObservation,
    DiagnosticResource,
    DiagnosticTraceStep,
)

def _serializable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(key): _serializable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serializable(item) for item in value]
    if isinstance(value, (set, frozenset)):
        normalized = [_serializable(item) for item in value]
        return sorted(
            normalized,
            key=lambda item: json.dumps(
                item,
                ensure_ascii=False,
                sort_keys=True,
                default=str,
            ),
        )
    return str(value)


def _diagnostic_translations(
    metadata: dict[str, Any],
    properties: dict[str, Any],
) -> dict[str, dict[str, str]]:
    declared = metadata.get("translations")
    message_translations = properties.get("atomdocs_message_translations")
    declared = declared if isinstance(declared, dict) else {}
    message_translations = (
        message_translations if isinstance(message_translations, dict) else {}
    )
    translations: dict[str, dict[str, str]] = {}
    for raw_locale in declared.keys() | message_translations.keys():
        locale = str(raw_locale).strip()
        if not locale:
            continue
        source = declared.get(raw_locale)
        source = source if isinstance(source, dict) else {}
        selected = {
            target: str(source[key]).strip()
            for key, target in (
                ("title", "rule_title"),
                ("explanation", "rule_explanation"),
                ("remediation", "rule_remediation"),
            )
            if source.get(key) is not None and str(source[key]).strip()
        }
        message = message_translations.get(raw_locale)
        if message is not None and str(message).strip():
            selected["message"] = str(message).strip()
        if selected:
            translations[locale] = selected
    return translations


def _instance_by_identity(
    identity: str,
    instances: dict[str, Instance],
) -> Instance | None:
    direct = instances.get(identity)
    if direct is not None:
        return direct
    exact = next(
        (instance for instance in instances.values() if instance.id == identity), None
    )
    if exact is not None:
        return exact
    prefixed = [
        instance
        for instance in instances.values()
        if instance.id.startswith(f"{identity}-")
    ]
    return prefixed[0] if len(prefixed) == 1 else None


def _object_location(instance: Instance) -> DiagnosticLocation:
    return DiagnosticLocation(
        resource=DiagnosticResource(kind="object", id=instance.id),
        selection={
            "class_id": instance.class_.id,
            "record_id": instance.record_id,
        },
    )


def _subject_location(
    subject: str,
    instances: dict[str, Instance],
) -> DiagnosticLocation | None:
    instance = _instance_by_identity(subject, instances)
    return _object_location(instance) if instance is not None else None


def _evidence_ref(
    declared: Any,
    instances: dict[str, Instance],
) -> DiagnosticEvidence:
    descriptor = declared if isinstance(declared, dict) else {}
    evidence_id = str(descriptor.get("id", declared))
    field_id = str(descriptor.get("field_id", "")).strip()
    role = str(descriptor.get("role", "input"))
    declared_label = str(descriptor.get("label", "")).strip()
    instance = _instance_by_identity(evidence_id, instances)
    if instance is None:
        return DiagnosticEvidence(
            id=evidence_id,
            role=role,
            label=declared_label or evidence_id,
            location=DiagnosticLocation(
                resource=DiagnosticResource(kind="object", id=evidence_id),
                selection={},
            ),
        )
    property_ = instance.property(field_id) if field_id else None
    source_refs = (
        property_.source_refs if property_ is not None else instance.source_refs
    )
    source_locators = (
        property_.source_locators if property_ is not None else instance.source_locators
    )
    fingerprints = dict(
        property_.source_fingerprints
        if property_ is not None
        else instance.source_fingerprints
    )
    source_locations = tuple(
        DiagnosticLocation(
            resource=DiagnosticResource(kind="source", id=source_id),
            selection={
                **_source_locator_selection(
                    source_locators[index] if index < len(source_locators) else None
                ),
                "evidence_id": instance.id,
                "field_id": field_id or None,
            },
        )
        for index, source_id in enumerate(source_refs)
    )
    return DiagnosticEvidence(
        id=f"{instance.id}#{field_id}" if field_id else instance.id,
        role=role,
        label=declared_label or (field_id if field_id else instance.id),
        location=DiagnosticLocation(
            resource=DiagnosticResource(kind="object", id=instance.id),
            selection={
                "class_id": instance.class_.id,
                "record_id": instance.record_id,
                "field_id": field_id or None,
            },
        ),
        source_locations=source_locations,
        fingerprint=(
            property_.fingerprint if property_ is not None else instance.fingerprint
        )
        or next(iter(fingerprints.values()), None),
    )


def _source_locator_selection(locator: str | None) -> dict[str, Any]:
    selection: dict[str, Any] = {"locator": locator}
    if not locator:
        return selection
    cell = re.fullmatch(r"sheet:(.+):cell:([A-Z]+[1-9]\d*)", locator, re.IGNORECASE)
    range_ = re.fullmatch(
        r"sheet:(.+):range:([A-Z]+[1-9]\d*(?::[A-Z]+[1-9]\d*)?)",
        locator,
        re.IGNORECASE,
    )
    row = re.fullmatch(r"sheet:(.+):row:(\d+)", locator)
    rows = re.fullmatch(r"sheet:(.+):rows", locator)
    if cell:
        selection["spreadsheet"] = {
            "sheet": cell.group(1),
            "range": cell.group(2).upper(),
            "active_cell": cell.group(2).upper(),
        }
    elif range_:
        selected = range_.group(2).upper()
        selection["spreadsheet"] = {
            "sheet": range_.group(1),
            "range": selected,
            "active_cell": selected.split(":", 1)[0],
        }
    elif row:
        selection["spreadsheet"] = {
            "sheet": row.group(1),
            "row": int(row.group(2)),
        }
    elif rows:
        selection["spreadsheet"] = {"sheet": rows.group(1)}
    return selection


def _observations(
    declared: Any,
    actual: Any,
    expected: Any,
) -> tuple[DiagnosticObservation, ...]:
    if isinstance(declared, (list, tuple)):
        normalized: list[DiagnosticObservation] = []
        for index, item in enumerate(declared):
            if not isinstance(item, dict):
                continue
            normalized.append(
                DiagnosticObservation(
                    id=str(item.get("id", f"observation:{index + 1}")),
                    label=str(item.get("label", item.get("id", f"观察 {index + 1}"))),
                    actual=_serializable(item.get("actual")),
                    expected=_serializable(item.get("expected")),
                    operator=(
                        str(item["operator"])
                        if item.get("operator") is not None
                        else None
                    ),
                    unit=str(item["unit"]) if item.get("unit") is not None else None,
                    actual_label=(
                        str(item["actual_label"])
                        if item.get("actual_label") is not None
                        else None
                    ),
                    expected_label=(
                        str(item["expected_label"])
                        if item.get("expected_label") is not None
                        else None
                    ),
                )
            )
        if normalized:
            return tuple(normalized)
    if actual is None and expected is None:
        return ()
    return (
        DiagnosticObservation(
            id="observation:result",
            label="实际值与期望条件",
            actual=_serializable(actual),
            expected=_serializable(expected),
            operator="satisfies",
        ),
    )


def _trace_steps(
    declared: Any,
    observations: tuple[DiagnosticObservation, ...],
) -> tuple[tuple[str, ...], tuple[DiagnosticTraceStep, ...]]:
    trace = (
        tuple(str(item) for item in declared)
        if isinstance(declared, (list, tuple))
        else ()
    )
    if trace:
        steps = tuple(
            DiagnosticTraceStep(
                id=f"trace:{index + 1}",
                kind="derivation",
                label=label,
                inputs=(f"trace:{index}",) if index else (),
            )
            for index, label in enumerate(trace)
        )
        return trace, steps
    if not observations:
        return (), ()
    return (), (
        DiagnosticTraceStep(
            id="trace:evaluate",
            kind="evaluation",
            label="根据观察值评估规则条件",
            inputs=tuple(item.id for item in observations),
        ),
    )
