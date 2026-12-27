from __future__ import annotations

from pathlib import Path

import pytest

from atomdocs import (
    AnalysisFinding,
    AnalysisInput,
    AnalysisRule,
    AnalysisSourceDocument,
    DomainPlugin,
    PluginError,
    analysis_rules_for_inputs,
    builtin_analysis_rules,
    evaluate_static_analysis,
    run_static_analysis,
)
from atomdocs.errors import (
    DiagnosticLocation,
    DiagnosticPosition,
    DiagnosticRange,
    DiagnosticResource,
)
from atomdocs.fingerprints import fingerprint_value


def input_value(kind: str, value: object) -> AnalysisInput:
    return AnalysisInput(
        key=f"test:{kind}",
        kind=kind,
        fingerprint=fingerprint_value(value),
        value=value,
    )


def test_plugin_lint_rule_is_incremental_and_emits_shared_diagnostic(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    rule = AnalysisRule(
        id="example/title-required",
        version="1",
        title="标题必填",
        explanation="文档必须提供可识别标题。",
        layer="composition",
        input_kinds=("document",),
        check=lambda context: calls.append("check")
        or (
            ()
            if context.input("document").value.get("title")
            else (AnalysisFinding("document", "文档没有标题"),)
        ),
    )
    value = input_value("document", {"title": ""})

    first = run_static_analysis((rule,), (value,), cache_root=tmp_path / "cache")
    second = run_static_analysis((rule,), (value,), cache_root=tmp_path / "cache")

    assert calls == ["check"]
    assert first.execution.executed == ("analysis-rule:example/title-required",)
    assert second.execution.reused == ("analysis-rule:example/title-required",)
    diagnostic = second.diagnostics[0]
    assert diagnostic.code == "example/title-required"
    assert diagnostic.severity == "warning"
    assert diagnostic.blocking is False
    assert diagnostic.rule is not None
    assert diagnostic.rule.title == "标题必填"


def test_lint_level_can_disable_or_promote_a_rule(tmp_path: Path) -> None:
    rule = AnalysisRule(
        id="example/finding",
        version="1",
        title="示例",
        explanation="示例规则。",
        layer="data",
        input_kinds=("objects",),
        check=lambda _: (AnalysisFinding("project", "发现问题"),),
    )
    value = input_value("objects", {})

    allowed = run_static_analysis(
        (rule,),
        (value,),
        levels={rule.id: "allow"},
        cache_root=tmp_path / "allow",
    )
    denied = run_static_analysis(
        (rule,),
        (value,),
        levels={rule.id: "error"},
        cache_root=tmp_path / "deny",
    )

    assert allowed.rules == ()
    assert allowed.diagnostics == ()
    assert denied.passed is False
    assert denied.diagnostics[0].blocking is True
    assert denied.diagnostics[0].disposition == "block"


def test_compiler_safety_rule_cannot_be_disabled(tmp_path: Path) -> None:
    rule = AnalysisRule(
        id="atomdocs/safety/example",
        version="1",
        title="安全检查",
        explanation="编译器固有不变量。",
        layer="ingestion",
        input_kinds=("records",),
        check=lambda _: (),
        kind="safety",
        default_level="error",
    )
    with pytest.raises(ValueError, match="cannot be configured"):
        run_static_analysis(
            (rule,),
            (input_value("records", []),),
            levels={rule.id: "warning"},
            cache_root=tmp_path / "cache",
        )


def test_domain_plugin_accepts_only_lint_rules() -> None:
    lint = AnalysisRule(
        id="example/lint",
        version="1",
        title="示例",
        explanation="示例规则。",
        layer="data",
        input_kinds=("objects",),
        check=lambda _: (),
    )
    plugin = DomainPlugin(id="example", models={}, analysis_rules=(lint,)).validate()
    assert plugin.analysis_rules == (lint,)

    safety = AnalysisRule(
        id="example/safety",
        version="1",
        title="错误安全规则",
        explanation="插件不能拥有编译器安全语义。",
        layer="data",
        input_kinds=("objects",),
        check=lambda _: (),
        kind="safety",
        default_level="error",
    )
    with pytest.raises(PluginError, match="cannot define compiler safety"):
        DomainPlugin(id="example", models={}, analysis_rules=(safety,)).validate()


def test_analysis_input_is_deeply_read_only_and_rejects_live_runtime_objects() -> None:
    value = input_value(
        "document",
        {"title": "Original", "sections": [{"id": "overview"}]},
    )

    with pytest.raises(TypeError):
        value.value["title"] = "Mutated"
    with pytest.raises(TypeError):
        value.value["sections"][0]["id"] = "mutated"
    assert isinstance(value.value["sections"], tuple)

    with pytest.raises(ValueError, match="deterministic JSON"):
        AnalysisInput(
            key="test:project",
            kind="project",
            fingerprint=fingerprint_value("runtime-object"),
            value=object(),
        )
    with pytest.raises(ValueError, match="fingerprint does not match"):
        AnalysisInput(
            key="test:forged",
            kind="document",
            fingerprint=fingerprint_value({"title": "Other"}),
            value={"title": "Original"},
        )
    with pytest.raises(ValueError, match="fingerprint does not match"):
        AnalysisSourceDocument(
            path="draft.md",
            text="Original",
            fingerprint=fingerprint_value(
                {"path": "draft.md", "text": "Other"}
            ),
        )


def test_rule_failure_is_contained_at_the_analysis_boundary(tmp_path: Path) -> None:
    def broken(_context):
        raise RuntimeError("plugin exploded")

    rule = AnalysisRule(
        id="example/broken",
        version="1",
        title="故障规则",
        explanation="插件故障不能逃逸为非结构化崩溃。",
        layer="composition",
        input_kinds=("document",),
        check=broken,
    )
    value = input_value("document", {})

    with pytest.raises(
        ValueError,
        match="Analysis Rule 'example/broken' failed with RuntimeError: plugin exploded",
    ):
        evaluate_static_analysis((rule,), (value,))
    with pytest.raises(ValueError, match="Analysis Rule 'example/broken' failed"):
        run_static_analysis(
            (rule,),
            (value,),
            cache_root=tmp_path / "cache",
        )


def test_analysis_rejects_undeclared_inputs_and_unknown_configuration(
    tmp_path: Path,
) -> None:
    rule = AnalysisRule(
        id="example/rule",
        version="1",
        title="示例",
        explanation="示例规则。",
        layer="composition",
        input_kinds=("content",),
        check=lambda _: (),
    )
    with pytest.raises(ValueError, match="requires missing inputs"):
        run_static_analysis((rule,), (), cache_root=tmp_path / "missing")
    with pytest.raises(ValueError, match="unknown Analysis Rule"):
        run_static_analysis(
            (rule,),
            (input_value("content", {}),),
            levels={"unknown": "warning"},
            cache_root=tmp_path / "unknown",
        )


def test_rule_implementation_change_invalidates_cache_and_preserves_range(
    tmp_path: Path,
) -> None:
    location = DiagnosticLocation(
        resource=DiagnosticResource(kind="source", id="draft", path="draft.md"),
        range=DiagnosticRange(
            start=DiagnosticPosition(line=2, character=3),
            end=DiagnosticPosition(line=2, character=8),
        ),
    )

    def first_check(_context):
        return (AnalysisFinding("draft", "first", location=location),)

    def second_check(_context):
        return (AnalysisFinding("draft", "second", location=location),)

    def rule(check) -> AnalysisRule:
        return AnalysisRule(
            id="example/implementation",
            version="1",
            title="实现变更",
            explanation="实现变化必须使旧结果失效。",
            layer="composition",
            input_kinds=("document",),
            check=check,
        )

    value = input_value("document", {})
    first = run_static_analysis(
        (rule(first_check),),
        (value,),
        cache_root=tmp_path / "cache",
    )
    second = run_static_analysis(
        (rule(second_check),),
        (value,),
        cache_root=tmp_path / "cache",
    )

    assert first.diagnostics[0].message == "first"
    assert first.diagnostics[0].location == location
    assert second.diagnostics[0].message == "second"
    assert second.execution.reasons["analysis-rule:example/implementation"] == (
        "configuration-changed"
    )


def test_builtin_safety_rule_is_shared_by_memory_and_incremental_analysis(
    tmp_path: Path,
) -> None:
    document = AnalysisSourceDocument.create(
        "drafts/report.md",
        "Valid [[project.name]]\nBroken [[project.owner\n",
        uri="file:///workspace/drafts/report.md",
        version="7",
    )
    value = AnalysisInput(
        key=document.path,
        kind="source-documents",
        fingerprint=fingerprint_value([document.fingerprint]),
        value=(document,),
    )
    rules = analysis_rules_for_inputs(
        builtin_analysis_rules(),
        ("source-documents",),
    )

    editor_diagnostics = evaluate_static_analysis(rules, (value,))
    compiler_result = run_static_analysis(
        rules,
        (value,),
        cache_root=tmp_path / "cache",
    )

    assert editor_diagnostics == compiler_result.diagnostics
    diagnostic = editor_diagnostics[0]
    assert diagnostic.code == "atomdocs/safety/unclosed-wiki-link"
    assert diagnostic.blocking is True
    assert diagnostic.location is not None
    assert diagnostic.location.range == DiagnosticRange(
        start=DiagnosticPosition(line=1, character=7),
        end=DiagnosticPosition(line=1, character=22),
    )
    assert diagnostic.location.resource.version == "7"
