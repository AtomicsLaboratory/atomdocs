from decimal import Decimal

from pydantic import BaseModel, computed_field
import pytest

from atomdocs import describe_class, materialize_object, project_property_derivations


def ledger(budget, expense, *, units=("yuan", "yuan"), reported=None):
    spec = {"operator": "subtract", "unit": "yuan", "implementation_version": "margin/v1",
            "operands": [{"field": name, "unit": unit}
                         for name, unit in zip(("budget", "expense"), units)]}

    class Margin(BaseModel):
        budget: Decimal
        expense: Decimal

        @computed_field(json_schema_extra={"atomdocs_derivation": spec})
        @property
        def margin(self) -> Decimal:
            return self.budget - self.expense if reported is None else Decimal(reported)

    obj = materialize_object("m", describe_class("margin", Margin),
                             {"budget": budget, "expense": expense})
    return project_property_derivations({"m": obj})["property:m#margin"]


def test_subtract_preserves_order_and_negative_result():
    assert ledger("100.05", "100.06").formula == "100.05 − 100.06 = -0.01"
    assert ledger("1", "1").result_value == 0
    assert ledger("9", "2").fingerprint != ledger("2", "9").fingerprint


def test_subtract_rejects_different_units_wrong_arity_and_false_result():
    with pytest.raises(ValueError, match="matching units"):
        ledger("1", "2", units=("yuan", "wan"))
    with pytest.raises(ValueError, match="two operands"):
        ledger("1", "2", units=("yuan",))
    with pytest.raises(ValueError, match="replay produced"):
        ledger("1", "2", reported="1")
