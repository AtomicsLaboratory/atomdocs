"""Describe Pydantic classes as stable AtomDocs Data definitions."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from atomdocs.data_models import (
    Class,
    DerivationDefinition,
    DerivationOperandDefinition,
    Field,
    FieldKind,
    RelationKind,
)
from atomdocs.fingerprints import fingerprint_value


def describe_class(
    class_id: str,
    class_type: type[BaseModel],
    *,
    label: str = "",
    field_labels: dict[str, str] | None = None,
) -> Class:
    labels = field_labels or {}

    def field_definition(
        field_id: str,
        *,
        kind: FieldKind,
        annotation: str,
        extra: Any,
    ) -> Field:
        relation_kind = _relation_kind(extra)
        target_class = _target_class(extra)
        derivation = _derivation_definition(class_id, field_id, kind, extra)
        return Field(
            id=field_id,
            kind=kind,
            annotation=annotation,
            relation_kind=relation_kind,
            target_class=target_class,
            derivation=derivation,
            label=labels.get(field_id, ""),
            fingerprint=fingerprint_value(
                {
                    "class_id": class_id,
                    "field_id": field_id,
                    "kind": kind,
                    "annotation": annotation,
                    "relation_kind": relation_kind,
                    "target_class": target_class,
                    "derivation_fingerprint": (
                        derivation.fingerprint if derivation is not None else None
                    ),
                    "label": labels.get(field_id, ""),
                }
            ),
        )

    input_fields = tuple(
        field_definition(
            field_id,
            kind="input",
            annotation=_annotation(field.annotation),
            extra=field.json_schema_extra,
        )
        for field_id, field in class_type.model_fields.items()
    )
    computed_fields = tuple(
        field_definition(
            field_id,
            kind="computed",
            annotation=_annotation(field.return_type),
            extra=field.json_schema_extra,
        )
        for field_id, field in class_type.model_computed_fields.items()
    )
    fields = (*input_fields, *computed_fields)
    return Class(
        id=class_id,
        python_type=class_type,
        fields=fields,
        label=label,
        fingerprint=fingerprint_value(
            {
                "class_id": class_id,
                "python_type": (f"{class_type.__module__}.{class_type.__qualname__}"),
                "fields": [field.fingerprint for field in fields],
                "label": label,
            }
        ),
    )



def _annotation(value: Any) -> str:
    return getattr(value, "__qualname__", None) or str(value)


def _relation_kind(extra: Any) -> RelationKind | None:
    if not isinstance(extra, dict):
        return None
    value = extra.get("atomdocs_relation")
    if value is None:
        return None
    if value != "reference":
        raise ValueError(f"unsupported atomdocs relation kind: {value!r}")
    return "reference"


def _target_class(extra: Any) -> str | None:
    if not isinstance(extra, dict):
        return None
    value = extra.get("atomdocs_target_class", extra.get("atomdocs_target_model"))
    return str(value) if value is not None else None


def _derivation_definition(
    class_id: str,
    field_id: str,
    kind: FieldKind,
    extra: Any,
) -> DerivationDefinition | None:
    if not isinstance(extra, dict) or "atomdocs_derivation" not in extra:
        return None
    if kind != "computed":
        raise ValueError(
            f"input Field {class_id}.{field_id} cannot declare atomdocs_derivation"
        )
    raw = extra["atomdocs_derivation"]
    if not isinstance(raw, dict):
        raise ValueError(
            f"computed Field {class_id}.{field_id} derivation must be a dictionary"
        )
    operator = raw.get("operator")
    if operator not in {"sum", "subtract", "multiply", "divide"}:
        raise ValueError(
            f"computed Field {class_id}.{field_id} selects unsupported "
            f"derivation operator {operator!r}"
        )
    raw_operands = raw.get("operands")
    if not isinstance(raw_operands, (list, tuple)) or not raw_operands:
        raise ValueError(
            f"computed Field {class_id}.{field_id} derivation requires operands"
        )
    operands: list[DerivationOperandDefinition] = []
    for index, raw_operand in enumerate(raw_operands, start=1):
        if not isinstance(raw_operand, dict):
            raise ValueError(
                f"computed Field {class_id}.{field_id} operand {index} "
                "must be a dictionary"
            )
        selectors = {
            "property": "field" in raw_operand,
            "related_property": (
                "relation_field" in raw_operand
                or "target_field" in raw_operand
            ),
            "constant": "constant" in raw_operand,
        }
        selected = [name for name, present in selectors.items() if present]
        if len(selected) != 1:
            raise ValueError(
                f"computed Field {class_id}.{field_id} operand {index} must "
                "select exactly one of field, relation_field/target_field, constant"
            )
        operand_kind = selected[0]
        if operand_kind == "related_property" and not (
            raw_operand.get("relation_field") and raw_operand.get("target_field")
        ):
            raise ValueError(
                f"computed Field {class_id}.{field_id} related operand {index} "
                "requires relation_field and target_field"
            )
        definition_payload = {
            "kind": operand_kind,
            "field_id": (
                raw_operand.get("field")
                if operand_kind == "property"
                else raw_operand.get("target_field")
                if operand_kind == "related_property"
                else None
            ),
            "relation_field_id": raw_operand.get("relation_field"),
            "constant": (
                raw_operand.get("constant")
                if operand_kind == "constant"
                else None
            ),
            "label": str(raw_operand.get("label") or ""),
            "unit": str(raw_operand.get("unit") or ""),
        }
        operands.append(
            DerivationOperandDefinition(
                **definition_payload,
                fingerprint=fingerprint_value(definition_payload),
            )
        )
    unit = str(raw.get("unit") or "")
    implementation_version = str(raw.get("implementation_version") or "")
    if not implementation_version:
        raise ValueError(
            f"computed Field {class_id}.{field_id} derivation requires "
            "implementation_version"
        )
    definition_id = f"derivation-definition:{class_id}#{field_id}"
    fingerprint = fingerprint_value(
        {
            "id": definition_id,
            "operator": operator,
            "operands": [operand.fingerprint for operand in operands],
            "unit": unit,
            "implementation_version": implementation_version,
        }
    )
    return DerivationDefinition(
        id=definition_id,
        operator=operator,
        operands=tuple(operands),
        unit=unit,
        implementation_version=implementation_version,
        fingerprint=fingerprint,
    )
