from atomdocs import (
    Diagnostic,
    DiagnosticLocation,
    DiagnosticRange,
    DiagnosticResource,
    diagnostic_fingerprint,
)


def test_diagnostic_identity_is_stable_while_payload_fingerprint_changes() -> None:
    location = DiagnosticLocation(
        resource=DiagnosticResource(kind="file", id="models.py", path="data/models.py"),
        range=DiagnosticRange.from_offsets("first\nsecond", 6, 12),
    )

    first = Diagnostic(
        code="QG-DATA-MODEL",
        category="ModelValidation",
        layer="data",
        subject="Project",
        message="first message",
        location=location,
    ).as_dict()
    second = Diagnostic(
        code="QG-DATA-MODEL",
        category="ModelValidation",
        layer="data",
        subject="Project",
        message="updated message",
        location=location,
    ).as_dict()

    assert first["schema_version"] == "2"
    assert first["id"] == second["id"]
    assert first["fingerprint"] != second["fingerprint"]
    assert first["location"]["range"] == {
        "start": {"line": 1, "character": 0},
        "end": {"line": 1, "character": 6},
    }


def test_extended_diagnostic_payload_gets_a_fresh_fingerprint() -> None:
    document = Diagnostic(
        code="QG-CONTENT-REFERENCE",
        category="ContentError",
        layer="composition",
        message="invalid reference",
    ).as_dict()
    original = document["fingerprint"]
    document["scope"] = "draft:introduction:block:summary"
    document["fingerprint"] = diagnostic_fingerprint(document)

    assert document["fingerprint"] != original
    assert document["fingerprint"] == diagnostic_fingerprint(document)
