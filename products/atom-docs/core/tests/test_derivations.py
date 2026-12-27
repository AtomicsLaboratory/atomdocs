from decimal import Decimal

import pytest
from pydantic import BaseModel, Field as PydanticField, computed_field

from atomdocs import (
    JsonFieldOrigin,
    JsonRecord,
    describe_class,
    materialize_object,
    project_property_derivations,
)
from atomdocs.policy_diagnostics import _evidence_ref


class DerivationLine(BaseModel):
    value: Decimal


class DerivationTotal(BaseModel):
    line_refs: tuple[str, ...] = PydanticField(
        json_schema_extra={
            "atomdocs_relation": "reference",
            "atomdocs_target_class": "line",
        }
    )
    declared_values: tuple[Decimal, ...]

    @computed_field(
        json_schema_extra={
            "atomdocs_derivation": {
                "operator": "sum",
                "operands": [
                    {
                        "relation_field": "line_refs",
                        "target_field": "value",
                        "unit": "person_day",
                    }
                ],
                "unit": "person_day",
                "implementation_version": "test-total/v1",
            }
        }
    )
    @property
    def total(self) -> Decimal:
        return sum(self.declared_values, Decimal("0"))


def derivation_objects(*, declared_values: tuple[str, ...]) -> dict[str, object]:
    line_class = describe_class("line", DerivationLine)
    total_class = describe_class("total", DerivationTotal)
    return {
        "line:1": materialize_object(
            "line:1",
            line_class,
            {"value": "10"},
            source_refs=("workload",),
            source_locators=("sheet:workload:row:1",),
        ),
        "line:2": materialize_object(
            "line:2",
            line_class,
            {"value": "20"},
            source_refs=("workload",),
            source_locators=("sheet:workload:row:2",),
        ),
        "total": materialize_object(
            "total",
            total_class,
            {
                "line_refs": ("line:1", "line:2"),
                "declared_values": declared_values,
            },
        ),
    }


def test_property_derivation_replays_related_operands_with_lineage() -> None:
    derivations = project_property_derivations(
        derivation_objects(declared_values=("10", "20"))
    )
    derivation = derivations["property:total#total"]

    assert derivation.formula == "10 + 20 = 30"
    assert derivation.definition.operator == "sum"
    assert derivation.definition.implementation_version == "test-total/v1"
    assert [operand.property_id for operand in derivation.operands] == [
        "property:line:1#value",
        "property:line:2#value",
    ]
    assert derivation.operands[0].source_locators == (
        "sheet:workload:row:1",
    )
    assert derivation.fingerprint.startswith("sha256:")


def test_property_derivation_blocks_when_replay_differs_from_result() -> None:
    with pytest.raises(ValueError, match="replay produced 30, actual value is 31"):
        project_property_derivations(
            derivation_objects(declared_values=("10", "21"))
        )


def test_field_origin_drives_property_and_policy_evidence_location() -> None:
    line_class = describe_class("line", DerivationLine)
    instance = materialize_object(
        "line:1",
        line_class,
        {"value": "10"},
        source_refs=("workload",),
        source_locators=("sheet:workload:row:7",),
        source_fingerprints=(("workload", "sha256:source"),),
        field_origins={
            "value": (
                JsonFieldOrigin(
                    source_ref="workload",
                    locator="sheet:workload:cell:F7",
                ),
            )
        },
    )

    assert instance.property("value").source_locators == ("sheet:workload:cell:F7",)
    evidence = _evidence_ref(
        {
            "id": instance.id,
            "field_id": "value",
            "role": "actual",
            "label": "申报工价",
        },
        {instance.id: instance},
    ).as_dict()

    assert evidence["id"] == "line:1#value"
    assert evidence["role"] == "actual"
    assert evidence["source_locations"][0]["selection"] == {
        "locator": "sheet:workload:cell:F7",
        "spreadsheet": {
            "sheet": "workload",
            "range": "F7",
            "active_cell": "F7",
        },
        "evidence_id": "line:1",
        "field_id": "value",
    }


def test_field_origins_keep_source_and_locator_positions_aligned() -> None:
    line_class = describe_class("line", DerivationLine)
    instance = materialize_object(
        "line:1",
        line_class,
        {"value": "10"},
        source_refs=("workload",),
        source_fingerprints=(("workload", "sha256:source"),),
        field_origins={
            "value": (
                JsonFieldOrigin(
                    source_ref="workload",
                    locator="sheet:workload:cell:F7",
                ),
                JsonFieldOrigin(
                    source_ref="workload",
                    locator="sheet:workload:cell:F8",
                ),
            )
        },
    )

    property_ = instance.property("value")
    assert property_.source_refs == ("workload", "workload")
    assert property_.source_locators == (
        "sheet:workload:cell:F7",
        "sheet:workload:cell:F8",
    )
    assert property_.source_fingerprints == (
        ("workload", "sha256:source"),
        ("workload", "sha256:source"),
    )


def test_record_rejects_field_origin_outside_declared_envelope() -> None:
    with pytest.raises(ValueError, match="is not present in record payload"):
        JsonRecord.model_validate(
            {
                "id": "line:1",
                "model": "line",
                "payload": {"value": "10"},
                "source_refs": ["workload"],
                "field_origins": {
                    "missing": [
                        {
                            "source_ref": "workload",
                            "locator": "sheet:workload:cell:F7",
                        }
                    ]
                },
            }
        )

    with pytest.raises(ValueError, match="is not declared in record source_refs"):
        JsonRecord.model_validate(
            {
                "id": "line:1",
                "model": "line",
                "payload": {"value": "10"},
                "source_refs": ["workload"],
                "field_origins": {
                    "value": [
                        {
                            "source_ref": "other",
                            "locator": "sheet:workload:cell:F7",
                        }
                    ]
                },
            }
        )
