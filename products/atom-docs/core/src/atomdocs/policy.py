"""Run domain policy as ordinary pytest tests over validated instances."""

from __future__ import annotations

import io
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import pytest
import yaml

from atomdocs.contracts import PolicySpec
from atomdocs.content import Content
from atomdocs.data import Instance
from atomdocs.errors import (
    Diagnostic,
    DiagnosticEvidence,
    DiagnosticLocation,
    DiagnosticObservation,
    DiagnosticResource,
    DiagnosticRule,
    DiagnosticTraceStep,
    PolicyError,
    ProjectError,
    diagnostic_fingerprint,
)
from atomdocs.fingerprints import fingerprint_value


PolicyDisposition = Literal["block", "report"]
PolicySeverity = Literal["info", "warning", "error"]
DiagnosticReviewStatus = Literal["open"]


@dataclass(frozen=True, slots=True)
class DiagnosticInstance:
    """A derived diagnostic that content may consume as an explicit Instance."""

    id: str
    assertion_id: str
    severity: PolicySeverity
    disposition: PolicyDisposition
    subject: str
    passed: bool
    message: str
    rule_title: str
    rule_explanation: str
    rule_remediation: str | None = None
    actual: Any = None
    expected: Any = None
    inputs: dict[str, Any] = field(default_factory=dict)
    trace: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()
    observations: tuple[DiagnosticObservation, ...] = ()
    trace_steps: tuple[DiagnosticTraceStep, ...] = ()
    evidence_refs: tuple[DiagnosticEvidence, ...] = ()
    subject_location: DiagnosticLocation | None = None
    translations: dict[str, dict[str, str]] = field(default_factory=dict)
    source: str = ""
    review_status: DiagnosticReviewStatus = "open"

    @property
    def rule_id(self) -> str:
        """Compatibility alias; a Policy rule is now an assertion."""

        return self.assertion_id

    def as_dict(self) -> dict[str, Any]:
        value = self._value_dict()
        source_path, separator, symbol = self.source.partition("::")
        rule_location = DiagnosticLocation(
            resource=DiagnosticResource(
                kind="assertion",
                id=self.assertion_id,
                path=source_path or None,
            ),
            selection={
                "subject": self.subject,
                "symbol_id": self.source if separator else None,
                "symbol": symbol or None,
            },
        )
        diagnostic = Diagnostic(
            id=self.id,
            code=self.assertion_id,
            category=type(self).__name__,
            producer="atomdocs.policy",
            severity=self.severity,
            layer="data",
            phase="policy",
            subject=self.subject,
            message=self.message,
            location=self.subject_location or rule_location,
            rule=DiagnosticRule(
                kind="policy-assertion",
                id=self.assertion_id,
                title=self.rule_title,
                explanation=self.rule_explanation,
                remediation=self.rule_remediation,
                location=rule_location,
            ),
            verdict="pass" if self.passed else "fail",
            observations=self.observations,
            trace=self.trace_steps,
            evidence=self.evidence,
            evidence_refs=self.evidence_refs,
            blocking=self.disposition == "block" and not self.passed,
            disposition=self.disposition,
            translations=self.translations,
            details={
                "passed": self.passed,
                "actual": _serializable(self.actual),
                "expected": _serializable(self.expected),
                "inputs": {
                    key: _serializable(item) for key, item in self.inputs.items()
                },
                "trace": self.trace,
                "review_status": self.review_status,
            },
        ).as_dict()
        diagnostic.update({key: item for key, item in value.items() if key != "trace"})
        diagnostic["fingerprint"] = diagnostic_fingerprint(diagnostic)
        return diagnostic

    def _value_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "assertion_id": self.assertion_id,
            "rule_id": self.assertion_id,
            "severity": self.severity,
            "disposition": self.disposition,
            "subject": self.subject,
            "passed": self.passed,
            "message": self.message,
            "rule_title": self.rule_title,
            "rule_explanation": self.rule_explanation,
            "rule_remediation": self.rule_remediation,
            "actual": _serializable(self.actual),
            "expected": _serializable(self.expected),
            "inputs": {key: _serializable(value) for key, value in self.inputs.items()},
            "trace": self.trace,
            "evidence": self.evidence,
            "translations": self.translations,
            "source": self.source,
            "review_status": self.review_status,
        }

    @property
    def fingerprint(self) -> str:
        return fingerprint_value(self._value_dict())


# Keep the prior public name while callers migrate from a display-only record
# to a real derived Instance.
PolicyDiagnostic = DiagnosticInstance


@dataclass(frozen=True, slots=True)
class PolicyResult:
    paths: tuple[Path, ...]
    exit_code: int
    diagnostics: tuple[DiagnosticInstance, ...] = ()
    fingerprint: str = ""

    @property
    def passed(self) -> bool:
        return self.exit_code == int(pytest.ExitCode.OK)

    def as_context(self) -> dict[str, tuple[Any, ...]]:
        return {
            "items": tuple(
                diagnostic.message
                for diagnostic in self.diagnostics
                if not diagnostic.passed
            ),
            "rows": (
                ("规则", "结果", "级别", "处置", "对象", "说明"),
                *(
                    (
                        item.rule_id,
                        "通过" if item.passed else "异常",
                        item.severity,
                        item.disposition,
                        item.subject,
                        item.message,
                    )
                    for item in self.diagnostics
                ),
            ),
            "instances": tuple(item.as_dict() for item in self.diagnostics),
            "reportable_instances": tuple(
                item.as_dict()
                for item in self.diagnostics
                if not item.passed and item.disposition == "report"
            ),
        }

    @property
    def diagnostic_instances(self) -> tuple[DiagnosticInstance, ...]:
        return self.diagnostics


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
            _evidence_ref(str(evidence_id), self.instances)
            for evidence_id in selected_evidence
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
                evidence=tuple(selected_evidence),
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


def run_policy(
    project_root: Path,
    instances: dict[str, Instance],
    content: Content,
    plugin_paths: tuple[Path, ...],
    spec: PolicySpec | None,
) -> PolicyResult:
    paths = _policy_paths(project_root, plugin_paths, spec)
    if not paths:
        fingerprint = fingerprint_value([])
        return PolicyResult((), int(pytest.ExitCode.OK), (), fingerprint)
    config = _load_config(project_root, spec.config if spec else None)
    fixture_plugin = _PolicyFixtures(instances, content, config, project_root)
    reporter = _PolicyReporter(instances)
    args = [
        *(str(item) for item in paths),
        "-q",
        "--tb=short",
        "--disable-warnings",
        "--import-mode=importlib",
        "--rootdir",
        str(project_root),
    ]
    stdout = io.StringIO()
    stderr = io.StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        exit_code = int(pytest.main(args, plugins=[fixture_plugin, reporter]))
    diagnostics = tuple(reporter.diagnostics)
    result = PolicyResult(
        paths,
        exit_code,
        diagnostics,
        fingerprint_value([item.as_dict() for item in diagnostics]),
    )
    if not result.passed:
        details = "\n".join(
            item.strip()
            for item in (stdout.getvalue(), stderr.getvalue())
            if item.strip()
        )
        suffix = f"\n{details}" if details else ""
        error = PolicyError(
            f"[QG-CONTENT-POLICY] pytest Policy failed with exit code {exit_code}"
            f"{suffix}"
        )
        error.diagnostic_instances = diagnostics
        raise error
    return result


def _policy_paths(
    root: Path,
    plugin_paths: tuple[Path, ...],
    spec: PolicySpec | None,
) -> tuple[Path, ...]:
    candidates = [Path(item).resolve() for item in plugin_paths]
    if spec:
        candidates.extend((root / item).resolve() for item in spec.paths)
    missing = [item for item in candidates if not item.exists()]
    if missing:
        raise ProjectError(f"policy paths not found: {[str(item) for item in missing]}")
    return tuple(dict.fromkeys(candidates))


def _load_config(root: Path, path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    resolved = (root / path).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ProjectError(f"policy config escapes the local project: {path}") from exc
    if not resolved.is_file():
        raise ProjectError(f"policy config not found: {resolved}")
    try:
        value = yaml.safe_load(resolved.read_text(encoding="utf-8"))
    except (yaml.YAMLError, OSError) as exc:
        raise ProjectError(f"cannot load policy config {resolved}: {exc}") from exc
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ProjectError("policy config must be a YAML object")
    return value


def _serializable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(key): _serializable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serializable(item) for item in value]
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
    evidence_id: str,
    instances: dict[str, Instance],
) -> DiagnosticEvidence:
    instance = _instance_by_identity(evidence_id, instances)
    if instance is None:
        return DiagnosticEvidence(
            id=evidence_id,
            role="input",
            label=evidence_id,
            location=DiagnosticLocation(
                resource=DiagnosticResource(kind="object", id=evidence_id),
                selection={},
            ),
        )
    fingerprints = dict(instance.source_fingerprints)
    source_locations = tuple(
        DiagnosticLocation(
            resource=DiagnosticResource(kind="source", id=source_id),
            selection={
                "locator": (
                    instance.source_locators[index]
                    if index < len(instance.source_locators)
                    else None
                ),
                "evidence_id": instance.id,
            },
        )
        for index, source_id in enumerate(instance.source_refs)
    )
    return DiagnosticEvidence(
        id=instance.id,
        role="input",
        label=instance.id,
        location=_object_location(instance),
        source_locations=source_locations,
        fingerprint=instance.fingerprint or next(iter(fingerprints.values()), None),
    )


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
