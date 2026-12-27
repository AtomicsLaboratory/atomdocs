"""Compiler-owned static analysis passes and plugin Linter execution."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from atomdocs.errors import (
    Diagnostic,
    DiagnosticLayer,
    DiagnosticLocation,
    DiagnosticPosition,
    DiagnosticRange,
    DiagnosticResource,
    DiagnosticRule,
)
from atomdocs.fingerprints import fingerprint_value
from atomdocs.incremental import (
    ArtifactStore,
    BuildArtifact,
    BuildNode,
    IncrementalExecution,
    IncrementalExecutor,
    implementation_fingerprint,
    project_artifact_store,
)

AnalysisLevel = Literal["allow", "info", "warning", "error"]
AnalysisRuleKind = Literal["safety", "lint"]


class _ReadOnlyObject(dict[str, Any]):
    """A JSON object snapshot that rejects every mutating operation."""

    @staticmethod
    def _reject(*_args: Any, **_kwargs: Any) -> None:
        raise TypeError("analysis snapshots are read-only")

    __setitem__ = _reject
    __delitem__ = _reject
    clear = _reject
    pop = _reject
    popitem = _reject
    setdefault = _reject
    update = _reject


@dataclass(frozen=True, slots=True)
class AnalysisInput:
    """One typed compiler IR exposed read-only to an Analysis Pass."""

    key: str
    kind: str
    fingerprint: str
    value: Any

    def __post_init__(self) -> None:
        if not self.key.strip() or not self.kind.strip():
            raise ValueError("Analysis Input key and kind must not be empty")
        _require_fingerprint(self.fingerprint, "Analysis Input fingerprint")
        if self.kind == "source-documents":
            if not isinstance(self.value, tuple) or any(
                not isinstance(document, AnalysisSourceDocument)
                for document in self.value
            ):
                raise ValueError(
                    "source-documents Analysis Input must contain immutable snapshots"
                )
            expected = fingerprint_value(
                [document.fingerprint for document in self.value]
            )
            if self.fingerprint != expected:
                raise ValueError("Analysis Input fingerprint does not match its value")
            return
        readonly = _readonly_json_value(self.value)
        if self.fingerprint != fingerprint_value(self.value):
            raise ValueError("Analysis Input fingerprint does not match its value")
        object.__setattr__(self, "value", readonly)


@dataclass(frozen=True, slots=True)
class AnalysisSourceDocument:
    """Immutable UTF-8 source snapshot shared by compiler and editor analysis."""

    path: str
    text: str
    fingerprint: str
    uri: str | None = None
    version: str | None = None

    @classmethod
    def create(
        cls,
        path: str,
        text: str,
        *,
        uri: str | None = None,
        version: str | None = None,
    ) -> "AnalysisSourceDocument":
        return cls(
            path=path,
            text=text,
            fingerprint=fingerprint_value({"path": path, "text": text}),
            uri=uri,
            version=version,
        )

    def __post_init__(self) -> None:
        if not self.path.strip():
            raise ValueError("Analysis Source Document path must not be empty")
        _require_fingerprint(
            self.fingerprint,
            "Analysis Source Document fingerprint",
        )
        if self.fingerprint != fingerprint_value(
            {"path": self.path, "text": self.text}
        ):
            raise ValueError(
                "Analysis Source Document fingerprint does not match its source"
            )


@dataclass(frozen=True, slots=True)
class AnalysisFinding:
    """Rule-local finding before compiler severity and blocking policy is applied."""

    subject: str
    message: str
    location: DiagnosticLocation | None = None
    evidence: tuple[str, ...] = ()
    details: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.subject.strip() or not self.message.strip():
            raise ValueError("Analysis Finding subject and message must not be empty")

    def as_dict(self) -> dict[str, Any]:
        return {
            "subject": self.subject,
            "message": self.message,
            "location": self.location.as_dict() if self.location is not None else None,
            "evidence": self.evidence,
            "details": self.details,
        }

    @classmethod
    def from_dict(cls, document: dict[str, Any]) -> "AnalysisFinding":
        subject = document.get("subject")
        message = document.get("message")
        if not isinstance(subject, str) or not isinstance(message, str):
            raise ValueError("cached Analysis Finding is invalid")
        raw_location = document.get("location")
        location = None
        if raw_location is not None:
            if not isinstance(raw_location, dict):
                raise ValueError("cached Analysis Finding location is invalid")
            raw_resource = raw_location.get("resource")
            if not isinstance(raw_resource, dict):
                raise ValueError("cached Analysis Finding resource is invalid")
            raw_range = raw_location.get("range")
            selected_range = None
            if raw_range is not None:
                if not isinstance(raw_range, dict):
                    raise ValueError("cached Analysis Finding range is invalid")
                selected_range = DiagnosticRange(
                    start=_diagnostic_position(raw_range.get("start")),
                    end=_diagnostic_position(raw_range.get("end")),
                )
            location = DiagnosticLocation(
                resource=DiagnosticResource(
                    kind=str(raw_resource.get("kind") or ""),
                    id=str(raw_resource.get("id") or ""),
                    path=_optional_text(raw_resource.get("path")),
                    uri=_optional_text(raw_resource.get("uri")),
                    version=_optional_text(raw_resource.get("version")),
                ),
                range=selected_range,
                selection=(
                    dict(raw_location.get("selection", {}))
                    if isinstance(raw_location.get("selection", {}), dict)
                    else {}
                ),
            )
        evidence = document.get("evidence", ())
        details = document.get("details", {})
        if not isinstance(evidence, (list, tuple)) or not isinstance(details, dict):
            raise ValueError("cached Analysis Finding evidence is invalid")
        return cls(
            subject=subject,
            message=message,
            location=location,
            evidence=tuple(str(item) for item in evidence),
            details=dict(details),
        )


@dataclass(frozen=True, slots=True)
class AnalysisContext:
    """The exact declared IR inputs available to one Analysis Pass."""

    inputs: dict[str, AnalysisInput]

    def __post_init__(self) -> None:
        object.__setattr__(self, "inputs", _ReadOnlyObject(self.inputs))

    def input(self, kind: str) -> AnalysisInput:
        try:
            return self.inputs[kind]
        except KeyError as exc:
            raise KeyError(kind) from exc


AnalysisCheck = Callable[[AnalysisContext], Iterable[AnalysisFinding]]


@dataclass(frozen=True, slots=True)
class AnalysisRule:
    """One versioned compiler safety check or independently cacheable Lint rule."""

    id: str
    version: str
    title: str
    explanation: str
    layer: DiagnosticLayer
    input_kinds: tuple[str, ...]
    check: AnalysisCheck
    kind: AnalysisRuleKind = "lint"
    default_level: AnalysisLevel = "warning"
    remediation: str | None = None

    def __post_init__(self) -> None:
        for label, value in (
            ("id", self.id),
            ("version", self.version),
            ("title", self.title),
            ("explanation", self.explanation),
        ):
            if not value.strip():
                raise ValueError(f"Analysis Rule {label} must not be empty")
        if len(set(self.input_kinds)) != len(self.input_kinds):
            raise ValueError(f"Analysis Rule {self.id!r} inputs must be unique")
        if not self.input_kinds:
            raise ValueError(f"Analysis Rule {self.id!r} must declare an input")
        if not callable(self.check):
            raise ValueError(f"Analysis Rule {self.id!r} check must be callable")
        if self.kind == "safety" and self.default_level != "error":
            raise ValueError("compiler safety rules must have error level")


@dataclass(frozen=True, slots=True)
class StaticAnalysisResult:
    rules: tuple[str, ...]
    diagnostics: tuple[Diagnostic, ...]
    execution: IncrementalExecution
    fingerprint: str

    @property
    def passed(self) -> bool:
        return not any(diagnostic.blocking for diagnostic in self.diagnostics)


def run_static_analysis(
    rules: Iterable[AnalysisRule],
    inputs: Iterable[AnalysisInput],
    *,
    levels: dict[str, AnalysisLevel] | None = None,
    cache_root: str | Path,
) -> StaticAnalysisResult:
    """Run compiler and plugin checks through the persistent incremental graph."""

    selected_rules = _rule_catalog(rules)
    selected_inputs = _input_catalog(inputs)
    configured = dict(levels or {})
    unknown = set(configured) - set(selected_rules)
    if unknown:
        raise ValueError(f"unknown Analysis Rule configuration: {sorted(unknown)}")
    build_inputs = tuple(
        BuildArtifact.input(
            f"analysis-input:{kind}",
            kind,
            {"key": value.key, "kind": kind, "fingerprint": value.fingerprint},
            fingerprint=value.fingerprint,
        )
        for kind, value in selected_inputs.items()
    )
    nodes: list[BuildNode] = []
    active_rules: list[tuple[AnalysisRule, AnalysisLevel]] = []
    for rule in selected_rules.values():
        level = configured.get(rule.id, rule.default_level)
        if rule.kind == "safety" and level != "error":
            raise ValueError(f"compiler safety rule {rule.id!r} cannot be configured")
        if level == "allow":
            continue
        missing = set(rule.input_kinds) - set(selected_inputs)
        if missing:
            raise ValueError(
                f"Analysis Rule {rule.id!r} requires missing inputs: {sorted(missing)}"
            )
        context = AnalysisContext(
            {kind: selected_inputs[kind] for kind in rule.input_kinds}
        )
        active_rules.append((rule, level))
        nodes.append(
            BuildNode(
                key=f"analysis-rule:{rule.id}",
                kind="diagnostic-set",
                producer=rule.id,
                producer_version=rule.version,
                dependencies=tuple(
                    f"analysis-input:{kind}" for kind in rule.input_kinds
                ),
                configuration={
                    "kind": rule.kind,
                    "level": level,
                    "title": rule.title,
                    "explanation": rule.explanation,
                    "remediation": rule.remediation,
                    "implementation_fingerprint": implementation_fingerprint(rule.check),
                },
                action=lambda _dependencies, rule=rule, context=context: {
                    "findings": [
                        finding.as_dict()
                        for finding in _rule_findings(rule, context)
                    ]
                },
            )
        )
    execution = IncrementalExecutor(
        project_artifact_store(Path(cache_root).parents[3], "analysis")
        if Path(cache_root).name == "analysis"
        else ArtifactStore(cache_root)
    ).execute(
        nodes,
        inputs=build_inputs,
    )
    diagnostics: list[Diagnostic] = []
    for rule, level in active_rules:
        payload = execution.artifact(f"analysis-rule:{rule.id}").payload
        raw_findings = payload.get("findings") if isinstance(payload, dict) else None
        if not isinstance(raw_findings, list):
            raise ValueError(f"Analysis Rule {rule.id!r} returned invalid findings")
        diagnostics.extend(
            _diagnostic(rule, level, AnalysisFinding.from_dict(item))
            for item in raw_findings
            if isinstance(item, dict)
        )
        if len([item for item in raw_findings if isinstance(item, dict)]) != len(
            raw_findings
        ):
            raise ValueError(f"Analysis Rule {rule.id!r} returned invalid findings")
    selected_diagnostics = tuple(diagnostics)
    return StaticAnalysisResult(
        rules=tuple(rule.id for rule, _ in active_rules),
        diagnostics=selected_diagnostics,
        execution=execution,
        fingerprint=fingerprint_value(
            [diagnostic.as_dict() for diagnostic in selected_diagnostics]
        ),
    )


def analysis_rules_for_inputs(
    rules: Iterable[AnalysisRule],
    input_kinds: Iterable[str],
) -> tuple[AnalysisRule, ...]:
    """Select rules whose declared dependency set is available to a caller."""

    available = set(input_kinds)
    return tuple(
        rule
        for rule in _rule_catalog(rules).values()
        if set(rule.input_kinds) <= available
    )


def evaluate_static_analysis(
    rules: Iterable[AnalysisRule],
    inputs: Iterable[AnalysisInput],
    *,
    levels: dict[str, AnalysisLevel] | None = None,
) -> tuple[Diagnostic, ...]:
    """Evaluate the same Rule contract in memory for editor-time feedback."""

    selected_rules = _rule_catalog(rules)
    selected_inputs = _input_catalog(inputs)
    configured = dict(levels or {})
    unknown = set(configured) - set(selected_rules)
    if unknown:
        raise ValueError(f"unknown Analysis Rule configuration: {sorted(unknown)}")
    diagnostics: list[Diagnostic] = []
    for rule in selected_rules.values():
        level = configured.get(rule.id, rule.default_level)
        if rule.kind == "safety" and level != "error":
            raise ValueError(f"compiler safety rule {rule.id!r} cannot be configured")
        if level == "allow":
            continue
        missing = set(rule.input_kinds) - set(selected_inputs)
        if missing:
            raise ValueError(
                f"Analysis Rule {rule.id!r} requires missing inputs: {sorted(missing)}"
            )
        context = AnalysisContext(
            {kind: selected_inputs[kind] for kind in rule.input_kinds}
        )
        diagnostics.extend(
            _diagnostic(rule, level, finding)
            for finding in _rule_findings(rule, context)
        )
    return tuple(diagnostics)


def builtin_analysis_rules() -> tuple[AnalysisRule, ...]:
    """Return compiler-versioned safety checks and universal Lints."""

    return (
        AnalysisRule(
            id="atomdocs/safety/unclosed-wiki-link",
            version="1",
            title="Wiki Link 必须闭合",
            explanation="结构化 Wiki Link 使用成对的 [[ 与 ]] 建立可解析引用。",
            remediation="补充缺失的 ]]，或删除未完成的 [[。",
            layer="composition",
            input_kinds=("source-documents",),
            check=_unclosed_wiki_links,
            kind="safety",
            default_level="error",
        ),
        AnalysisRule(
            id="atomdocs/content/media-alt-text",
            version="1",
            title="媒体 Block 必须提供替代文本",
            explanation=(
                "媒体内容需要可读的替代文本，供无障碍技术、纯文本目标和失败降级使用。"
            ),
            remediation="为媒体 Block 编写描述其信息目的的替代文本。",
            layer="composition",
            input_kinds=("content",),
            check=_media_alt_text,
            default_level="warning",
        ),
    )


def _unclosed_wiki_links(context: AnalysisContext) -> Iterable[AnalysisFinding]:
    documents = context.input("source-documents").value
    if not isinstance(documents, tuple) or any(
        not isinstance(document, AnalysisSourceDocument) for document in documents
    ):
        raise ValueError("source-documents Analysis Input must contain source snapshots")
    for document in documents:
        for line_number, line in enumerate(document.text.splitlines() or [""]):
            cursor = 0
            while True:
                start = line.find("[[", cursor)
                if start < 0:
                    break
                end = line.find("]]", start + 2)
                if end < 0:
                    yield AnalysisFinding(
                        subject=document.path,
                        message="Wiki Link requires a closing ]].",
                        location=DiagnosticLocation(
                            resource=DiagnosticResource(
                                kind="source",
                                id=document.path,
                                path=document.path,
                                uri=document.uri,
                                version=document.version,
                            ),
                            range=DiagnosticRange(
                                start=DiagnosticPosition(
                                    line=line_number,
                                    character=start,
                                ),
                                end=DiagnosticPosition(
                                    line=line_number,
                                    character=len(line),
                                ),
                            ),
                        ),
                        details={"syntax": "wiki-link"},
                    )
                    break
                cursor = end + 2


def _media_alt_text(context: AnalysisContext) -> Iterable[AnalysisFinding]:
    content = context.input("content").value
    graph = content.get("graph")
    nodes = graph.get("nodes") if isinstance(graph, dict) else None
    if not isinstance(nodes, tuple):
        raise ValueError("content Analysis Input must contain a Block Graph document")
    for block in nodes:
        if not isinstance(block, dict):
            raise ValueError("content Analysis Input Block must be an Object")
        block_id = str(block.get("id") or "")
        if block.get("kind") != "media" or str(block.get("alt_text") or "").strip():
            continue
        yield AnalysisFinding(
            subject=block_id,
            message=f"媒体 Block {block_id!r} 没有替代文本",
            location=DiagnosticLocation(
                resource=DiagnosticResource(kind="block", id=block_id),
                selection={"field": "alt_text"},
            ),
            details={"block_id": block_id},
        )


def _diagnostic(
    rule: AnalysisRule,
    level: AnalysisLevel,
    finding: AnalysisFinding,
) -> Diagnostic:
    severity = "warning" if level == "allow" else level
    blocking = rule.kind == "safety" or level == "error"
    return Diagnostic(
        code=rule.id,
        category="CompilerSafety" if rule.kind == "safety" else "Lint",
        producer=f"atomdocs.analysis:{rule.id}",
        severity=severity,
        layer=rule.layer,
        phase="static-analysis",
        subject=finding.subject,
        message=finding.message,
        location=finding.location,
        evidence=finding.evidence,
        rule=DiagnosticRule(
            kind="compiler-safety" if rule.kind == "safety" else "lint",
            id=rule.id,
            title=rule.title,
            explanation=rule.explanation,
            remediation=rule.remediation,
        ),
        verdict="fail",
        blocking=blocking,
        disposition="block" if blocking else "report",
        details=finding.details,
    )


def _rule_findings(
    rule: AnalysisRule,
    context: AnalysisContext,
) -> tuple[AnalysisFinding, ...]:
    try:
        findings = tuple(rule.check(context))
    except Exception as exc:
        raise ValueError(
            f"Analysis Rule {rule.id!r} failed with {type(exc).__name__}: {exc}"
        ) from exc
    if any(not isinstance(finding, AnalysisFinding) for finding in findings):
        raise ValueError(
            f"Analysis Rule {rule.id!r} must return Analysis Finding values"
        )
    return findings


def _rule_catalog(rules: Iterable[AnalysisRule]) -> dict[str, AnalysisRule]:
    selected: dict[str, AnalysisRule] = {}
    for rule in rules:
        if rule.id in selected:
            raise ValueError(f"duplicate Analysis Rule id: {rule.id}")
        selected[rule.id] = rule
    return selected


def _input_catalog(inputs: Iterable[AnalysisInput]) -> dict[str, AnalysisInput]:
    selected: dict[str, AnalysisInput] = {}
    for value in inputs:
        if value.kind in selected:
            raise ValueError(f"duplicate Analysis Input kind: {value.kind}")
        selected[value.kind] = value
    return selected


def _require_fingerprint(value: str, label: str) -> None:
    digest = value.removeprefix("sha256:")
    if len(digest) != 64 or any(
        character not in "0123456789abcdef" for character in digest
    ):
        raise ValueError(f"{label} must use sha256")


def _optional_text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _diagnostic_position(value: Any) -> DiagnosticPosition:
    if not isinstance(value, dict):
        raise ValueError("cached Analysis Finding position is invalid")
    line = value.get("line")
    character = value.get("character")
    if (
        not isinstance(line, int)
        or isinstance(line, bool)
        or line < 0
        or not isinstance(character, int)
        or isinstance(character, bool)
        or character < 0
    ):
        raise ValueError("cached Analysis Finding position is invalid")
    return DiagnosticPosition(line=line, character=character)


def _readonly_json_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return _ReadOnlyObject(
            {
                str(key): _readonly_json_value(item)
                for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
            }
        )
    if isinstance(value, (list, tuple)):
        return tuple(_readonly_json_value(item) for item in value)
    raise ValueError(
        "Analysis Input values must be deterministic JSON or source-documents"
    )
