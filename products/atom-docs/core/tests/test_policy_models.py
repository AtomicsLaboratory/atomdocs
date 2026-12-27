from decimal import Decimal

from atomdocs.errors import DiagnosticObservation, DiagnosticTraceStep
from atomdocs.policy_models import DiagnosticInstance


def test_policy_cache_round_trip_preserves_decimal_values() -> None:
    diagnostic = DiagnosticInstance(
        id="diagnostic:revenue",
        assertion_id="REVENUE-RECONCILIATION",
        severity="error",
        disposition="block",
        subject="report.total_revenue",
        passed=True,
        message="reconciled",
        rule_title="Revenue reconciliation",
        rule_explanation="Compare report and ledger revenue.",
        actual=Decimal("25900000"),
        expected=Decimal("25900000"),
        inputs={
            "report": Decimal("25900000"),
            "evidence": {"ledger.revenue", "report.revenue"},
            "range": (Decimal("1.5"), Decimal("2.5")),
        },
        observations=(
            DiagnosticObservation(
                id="observation:revenue",
                label="Revenue",
                actual=Decimal("25900000"),
                expected=Decimal("25900000"),
            ),
        ),
        trace_steps=(
            DiagnosticTraceStep(
                id="trace:revenue",
                kind="evaluation",
                label="Revenue",
                value=Decimal("25900000"),
            ),
        ),
    )

    restored = DiagnosticInstance.from_cache_document(diagnostic.cache_document())

    assert restored.actual == Decimal("25900000")
    assert restored.expected == Decimal("25900000")
    assert restored.inputs == {
        "report": Decimal("25900000"),
        "evidence": {"ledger.revenue", "report.revenue"},
        "range": (Decimal("1.5"), Decimal("2.5")),
    }
    assert restored.observations[0].actual == Decimal("25900000")
    assert restored.observations[0].expected == Decimal("25900000")
    assert restored.trace_steps[0].value == Decimal("25900000")
