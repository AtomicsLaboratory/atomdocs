"""Pytest fixture and reporting plugins for Policy execution."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from atomdocs.content import Content
from atomdocs.data import Instance
from atomdocs.policy_diagnostics import (
    _diagnostic_translations,
    _evidence_ref,
    _observations,
    _subject_location,
    _trace_steps,
)
from atomdocs.policy_models import DiagnosticInstance

class _PolicyFixtures:
    def __init__(
        self,
        instances: dict[str, Instance],
        content: Content,
        config: dict[str, Any],
        project_root: Path,
    ) -> None:
        self._instances = instances
        self._content = content
        self._config = config
        self._project_root = project_root

    @pytest.fixture(scope="session", name="instances")
    def instances_fixture(self) -> dict[str, Instance]:
        return self._instances

    @pytest.fixture(scope="session", name="content")
    def content_fixture(self) -> Content:
        return self._content

    @pytest.fixture(scope="session", name="policy_config")
    def policy_config_fixture(self) -> dict[str, Any]:
        return self._config

    @pytest.fixture(scope="session", name="project_root")
    def project_root_fixture(self) -> Path:
        return self._project_root


class _PolicyReporter:
    required_metadata = (
        "id",
        "title",
        "explanation",
        "severity",
        "disposition",
        "subject",
    )

    def __init__(self, instances: dict[str, Instance]) -> None:
        self.instances = instances
        self.diagnostics: list[DiagnosticInstance] = []

    def pytest_configure(self, config: pytest.Config) -> None:
        config.addinivalue_line(
            "markers",
            "atomdocs_policy(id, title, explanation, severity, disposition, subject, "
            "remediation=None): declare an explainable AtomDocs Policy Assertion",
        )

    def pytest_collection_modifyitems(
        self,
        config: pytest.Config,
        items: list[pytest.Item],
    ) -> None:
        del config
        for item in items:
            marker = item.get_closest_marker("atomdocs_policy")
            if marker is None:
                raise pytest.UsageError(
                    f"{item.nodeid}: Policy test is missing @pytest.mark.atomdocs_policy"
                )
            missing = [
                name
                for name in self.required_metadata
                if not str(marker.kwargs.get(name, "")).strip()
            ]
            if missing:
                raise pytest.UsageError(
                    f"{item.nodeid}: atomdocs_policy is missing readable metadata: "
                    f"{', '.join(missing)}"
                )

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(
        self,
        item: pytest.Item,
        call: pytest.CallInfo[Any],
    ) -> Any:
        outcome = yield
        report = outcome.get_result()
        if report.when != "call":
            return
        marker = item.get_closest_marker("atomdocs_policy")
        metadata = marker.kwargs if marker is not None else {}
        disposition = metadata.get("disposition", "block")
        severity = metadata.get("severity", "error")
        if disposition not in {"block", "report"}:
            raise pytest.UsageError(
                f"invalid atomdocs_policy disposition: {disposition!r}"
            )
        if severity not in {"info", "warning", "error"}:
            raise pytest.UsageError(f"invalid atomdocs_policy severity: {severity!r}")
        properties = dict(getattr(report, "user_properties", ()))
        selected_evidence = tuple(properties.get("atomdocs_evidence", ()))
        evidence_refs = tuple(
            _evidence_ref(evidence, self.instances) for evidence in selected_evidence
        )
        evidence_ids = tuple(
            str(evidence.get("id", "")) if isinstance(evidence, dict) else str(evidence)
            for evidence in selected_evidence
        )
        actual = properties.get("atomdocs_actual")
        expected = properties.get("atomdocs_expected")
        observations = _observations(
            properties.get("atomdocs_observations"),
            actual,
            expected,
        )
        trace, trace_steps = _trace_steps(
            properties.get("atomdocs_trace", ()),
            observations,
        )
        message = "passed"
        if report.failed:
            crash = getattr(report.longrepr, "reprcrash", None)
            message = (
                crash.message
                if crash is not None and getattr(crash, "message", "")
                else str(report.longrepr)
            )
            for prefix in ("AssertionError: ", "Failed: "):
                if message.startswith(prefix):
                    message = message.removeprefix(prefix)
            if disposition == "report":
                report.outcome = "passed"
        self.diagnostics.append(
            DiagnosticInstance(
                id=f"diagnostic:{str(metadata.get('id', item.nodeid))}:{item.nodeid}",
                assertion_id=str(metadata.get("id", item.nodeid)),
                severity=severity,
                disposition=disposition,
                subject=str(metadata.get("subject", "project")),
                passed=not report.failed
                if disposition == "block"
                else message == "passed",
                message=message,
                rule_title=str(metadata["title"]),
                rule_explanation=str(metadata["explanation"]),
                rule_remediation=(
                    str(metadata["remediation"])
                    if metadata.get("remediation") is not None
                    else None
                ),
                actual=actual,
                expected=expected,
                inputs=properties.get("atomdocs_inputs", {}),
                trace=trace,
                evidence=evidence_ids,
                observations=observations,
                trace_steps=trace_steps,
                evidence_refs=evidence_refs,
                subject_location=_subject_location(
                    str(metadata["subject"]), self.instances
                ),
                translations=_diagnostic_translations(metadata, properties),
                source=item.nodeid,
            )
        )
