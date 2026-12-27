"""Findings from a single compiler invocation, including partial projects."""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from atomdocs.build_models import BuildResult
from atomdocs.errors import AtomDocsError


def collect_findings(outcome: BuildResult | AtomDocsError) -> list[dict[str, Any]]:
    """Return available non-passing diagnostics in compiler order.

    No additional passes run. A blocked stage leaves later stages unevaluated.
    Omit Pydantic input snapshots (whole records for model-level errors).
    Domain messages and policy observations remain visible to the caller.
    """
    if isinstance(outcome, AtomDocsError):
        project = getattr(outcome, "partial_project", None)
        instances = getattr(outcome, "diagnostic_instances", ())
    else:
        project = outcome.project
        instances = (*outcome.policy.diagnostics, *outcome.analysis.diagnostics)

    findings = []
    if project is not None:
        findings.extend(item.as_dict() for item in project.ingestion_diagnostics)
        for item in project.data_diagnostics:
            if item.validation_errors:
                errors = tuple(
                    {key: error[key] for key in ("loc", "type", "msg") if key in error}
                    for error in item.validation_errors
                )
                item = replace(
                    item,
                    message=f"Record {item.record_id!r} failed validation for {item.class_id!r}",
                    validation_errors=errors,
                )
            findings.append(item.as_dict())
    findings.extend(
        item.as_dict() for item in instances if not getattr(item, "passed", False)
    )
    if isinstance(outcome, AtomDocsError) and not findings:
        findings.append(outcome.diagnostic.as_dict())
    return findings
