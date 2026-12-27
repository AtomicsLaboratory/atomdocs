"""Resolve, replay, and fingerprint Computed Property derivations."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from atomdocs.data_models import (
    DerivationDefinition,
    DerivationOperand,
    DerivationOperandDefinition,
    DerivationOperator,
    Object,
    Property,
    PropertyDerivation,
)
from atomdocs.fingerprints import fingerprint_value


def project_property_derivations(
    objects: dict[str, Object],
) -> dict[str, PropertyDerivation]:
    """Resolve and replay every declared Computed Property derivation."""

    derivations: dict[str, PropertyDerivation] = {}
    for object_id, object_ in sorted(objects.items()):
        for field in object_.class_.fields:
            definition = field.derivation
            if definition is None:
                continue
            result = object_.property(field.id)
            operands = _resolve_derivation_operands(
                object_, definition, objects
            )
            replayed = _replay_derivation(definition, operands)
            actual = _decimal_value(
                result.value,
                f"result Property {result.id!r}",
            )
            if replayed != actual:
                raise ValueError(
                    f"computed Property {result.id!r} derivation replay "
                    f"produced {replayed}, actual value is {actual}"
                )
            formula = _derivation_formula(
                definition.operator,
                operands,
                result.json_value,
            )
            derivation_id = f"derivation:{object_id}#{field.id}"
            fingerprint = fingerprint_value(
                {
                    "id": derivation_id,
                    "definition_fingerprint": definition.fingerprint,
                    "result_property_id": result.id,
                    "result_fingerprint": result.fingerprint,
                    "operands": [operand.fingerprint for operand in operands],
                    "formula": formula,
                }
            )
            derivations[result.id] = PropertyDerivation(
                id=derivation_id,
                definition=definition,
                result_property_id=result.id,
                result_object_id=result.object_id,
                result_class_id=result.class_id,
                result_field_id=result.field_id,
                result_value=result.value,
                result_json_value=result.json_value,
                operands=operands,
                formula=formula,
                fingerprint=fingerprint,
            )
    return derivations


def _resolve_derivation_operands(
    object_: Object,
    definition: DerivationDefinition,
    objects: dict[str, Object],
) -> tuple[DerivationOperand, ...]:
    resolved: list[DerivationOperand] = []
    for declared in definition.operands:
        if declared.kind == "constant":
            resolved.append(
                _constant_derivation_operand(declared, len(resolved) + 1)
            )
            continue
        if declared.kind == "property":
            assert declared.field_id is not None
            try:
                property_ = object_.property(declared.field_id)
            except KeyError as exc:
                raise ValueError(
                    f"derivation {definition.id!r} references missing Property "
                    f"{object_.id}#{declared.field_id}"
                ) from exc
            resolved.append(
                _property_derivation_operand(
                    declared, property_, len(resolved) + 1
                )
            )
            continue
        assert declared.relation_field_id is not None
        assert declared.field_id is not None
        try:
            relation_field = object_.class_.field(declared.relation_field_id)
        except KeyError as exc:
            raise ValueError(
                f"derivation {definition.id!r} references missing relation Field "
                f"{object_.class_.id}.{declared.relation_field_id}"
            ) from exc
        if relation_field.relation_kind != "reference":
            raise ValueError(
                f"derivation {definition.id!r} operand Field "
                f"{declared.relation_field_id!r} is not an explicit reference"
            )
        for target_id in _ordered_relation_targets(
            object_.value(declared.relation_field_id),
            object_.id,
            declared.relation_field_id,
        ):
            target = objects.get(target_id)
            if target is None:
                raise ValueError(
                    f"derivation {definition.id!r} references missing Object "
                    f"{target_id!r}"
                )
            try:
                property_ = target.property(declared.field_id)
            except KeyError as exc:
                raise ValueError(
                    f"derivation {definition.id!r} references missing Property "
                    f"{target_id}#{declared.field_id}"
                ) from exc
            resolved.append(
                _property_derivation_operand(
                    declared, property_, len(resolved) + 1
                )
            )
    if not resolved:
        raise ValueError(f"derivation {definition.id!r} resolved no operands")
    return tuple(resolved)


def _property_derivation_operand(
    definition: DerivationOperandDefinition,
    property_: Property,
    ordinal: int,
) -> DerivationOperand:
    identity = f"operand:{ordinal}:{property_.id}"
    fingerprint = fingerprint_value(
        {
            "id": identity,
            "definition_fingerprint": definition.fingerprint,
            "property_fingerprint": property_.fingerprint,
            "unit": definition.unit,
        }
    )
    return DerivationOperand(
        id=identity,
        ordinal=ordinal,
        kind=definition.kind,
        label=definition.label or property_.field.label or property_.field_id,
        value=property_.value,
        json_value=property_.json_value,
        unit=definition.unit,
        fingerprint=fingerprint,
        property_id=property_.id,
        object_id=property_.object_id,
        class_id=property_.class_id,
        field_id=property_.field_id,
        record_id=property_.record_id,
        source_refs=property_.source_refs,
        source_locators=property_.source_locators,
        source_fingerprints=property_.source_fingerprints,
    )


def _constant_derivation_operand(
    definition: DerivationOperandDefinition,
    ordinal: int,
) -> DerivationOperand:
    identity = f"operand:{ordinal}:constant"
    fingerprint = fingerprint_value(
        {
            "id": identity,
            "definition_fingerprint": definition.fingerprint,
            "value": definition.constant,
            "unit": definition.unit,
        }
    )
    return DerivationOperand(
        id=identity,
        ordinal=ordinal,
        kind="constant",
        label=definition.label or "constant",
        value=definition.constant,
        json_value=definition.constant,
        unit=definition.unit,
        fingerprint=fingerprint,
    )


def _replay_derivation(
    definition: DerivationDefinition,
    operands: tuple[DerivationOperand, ...],
) -> Decimal:
    values = tuple(
        _decimal_value(operand.value, f"derivation operand {operand.id!r}")
        for operand in operands
    )
    if definition.operator == "subtract":
        if len(values) != 2:
            raise ValueError(f"derivation {definition.id!r} subtract requires two operands")
        if any(operand.unit != definition.unit for operand in operands):
            raise ValueError(f"derivation {definition.id!r} subtract requires matching units")
        return values[0] - values[1]
    if definition.operator == "sum":
        if any(
            operand.unit
            and definition.unit
            and operand.unit != definition.unit
            for operand in operands
        ):
            raise ValueError(
                f"derivation {definition.id!r} sum operands must use result unit "
                f"{definition.unit!r}"
            )
        return sum(values, Decimal("0"))
    if definition.operator == "multiply":
        result = Decimal("1")
        for value in values:
            result *= value
        return result
    if len(values) != 2:
        raise ValueError(
            f"derivation {definition.id!r} divide operator requires two operands"
        )
    if values[1] == 0:
        raise ValueError(f"derivation {definition.id!r} divides by zero")
    return values[0] / values[1]


def _decimal_value(value: Any, subject: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{subject} must be numeric, got boolean")
    try:
        result = Decimal(str(value))
        if not result.is_finite():
            raise ValueError("non-finite operand")
        return result
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{subject} must be numeric, got {value!r}") from exc


def _derivation_formula(
    operator: DerivationOperator,
    operands: tuple[DerivationOperand, ...],
    result: Any,
) -> str:
    symbol = {"sum": " + ", "subtract": " − ", "multiply": " × ", "divide": " ÷ "}[operator]
    return f"{symbol.join(str(item.json_value) for item in operands)} = {result}"


def _ordered_relation_targets(
    value: Any,
    object_id: str,
    field_id: str,
) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    if isinstance(value, (tuple, list)) and all(
        isinstance(item, str) for item in value
    ):
        return tuple(dict.fromkeys(value))
    if isinstance(value, (set, frozenset)) and all(
        isinstance(item, str) for item in value
    ):
        return tuple(sorted(value))
    raise ValueError(
        f"object {object_id!r} reference Property {field_id!r} "
        "must contain an Object id or a collection of ids"
    )
