"""Discover and execute project Policy suites through pytest."""

from __future__ import annotations

import io
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

import pytest
import yaml

from atomdocs.content import Content
from atomdocs.contracts import PolicySpec
from atomdocs.data import Instance
from atomdocs.errors import PolicyError, ProjectError
from atomdocs.fingerprints import fingerprint_bytes, fingerprint_value
from atomdocs.incremental import (
    BuildArtifact,
    BuildNode,
    IncrementalExecutor,
    project_artifact_store,
)
from atomdocs.policy_models import DiagnosticInstance, PolicyResult
from atomdocs.policy_pytest import _PolicyFixtures, _PolicyReporter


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
    policy_sources = [
        {
            "path": path.relative_to(project_root).as_posix(),
            "fingerprint": fingerprint_bytes(path.read_bytes()),
        }
        for path in _policy_source_files(paths)
    ]
    review_file = project_root / "data" / "review-verdict.json"
    review_state = (
        {"exists": True, "fingerprint": fingerprint_bytes(review_file.read_bytes())}
        if review_file.is_file()
        else {"exists": False, "fingerprint": None}
    )
    input_artifacts = (
        BuildArtifact.input("policy:sources", "policy-sources", policy_sources),
        BuildArtifact.input(
            "policy:objects",
            "objects",
            [
                {"id": object_id, "fingerprint": object_.fingerprint}
                for object_id, object_ in sorted(instances.items())
            ],
        ),
        BuildArtifact.input(
            "policy:content",
            "content",
            {"fingerprint": content.fingerprint},
            fingerprint=content.fingerprint,
        ),
        BuildArtifact.input("policy:review", "review-verdict", review_state),
    )
    node_key = "policy:pytest-suite"
    execution = IncrementalExecutor(
        project_artifact_store(project_root, "policy")
    ).execute(
        (
            BuildNode(
                key=node_key,
                kind="policy-diagnostic-set",
                producer="atomdocs.pytest-policy",
                producer_version="2",
                dependencies=tuple(item.key for item in input_artifacts),
                configuration={"config": config},
                action=lambda _dependencies: _policy_result_document(
                    _execute_policy(project_root, instances, content, paths, config)
                ),
            ),
        ),
        inputs=input_artifacts,
        targets=(node_key,),
    )
    payload = execution.artifact(node_key).payload
    if not isinstance(payload, dict):
        raise PolicyError("[QG-CONTENT-POLICY] cached Policy result is invalid")
    try:
        result = _policy_result_from_document(payload, project_root, execution)
    except ValueError as exc:
        raise PolicyError(
            f"[QG-CONTENT-POLICY] cached Policy result is invalid: {exc}"
        ) from exc
    _raise_failed_policy(result)
    return result


def _execute_policy(
    project_root: Path,
    instances: dict[str, Instance],
    content: Content,
    paths: tuple[Path, ...],
    config: dict[str, Any],
) -> PolicyResult:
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
    policy_stems = {file.stem for file in _policy_source_files(paths)}
    stale_keys = [
        name
        for name in list(sys.modules)
        if name in policy_stems
        or any(name.endswith(f".{stem}") for stem in policy_stems)
    ]
    for key in stale_keys:
        sys.modules.pop(key, None)
    with redirect_stdout(stdout), redirect_stderr(stderr):
        exit_code = int(pytest.main(args, plugins=[fixture_plugin, reporter]))
    diagnostics = tuple(reporter.diagnostics)
    result = PolicyResult(
        paths,
        exit_code,
        diagnostics,
        fingerprint_value([item.as_dict() for item in diagnostics]),
        failure_details="\n".join(
            item.strip()
            for item in (stdout.getvalue(), stderr.getvalue())
            if item.strip()
        ),
    )
    return result


def _raise_failed_policy(result: PolicyResult) -> None:
    if result.passed:
        return
    error = PolicyError(
        f"[QG-CONTENT-POLICY] pytest Policy failed with exit code {result.exit_code}"
        f"{f'\n{result.failure_details}' if result.failure_details else ''}"
    )
    error.diagnostic_instances = result.diagnostics
    raise error


def _policy_source_files(paths: tuple[Path, ...]) -> tuple[Path, ...]:
    files: set[Path] = set()
    for path in paths:
        if path.is_file():
            files.add(path)
        elif path.is_dir():
            files.update(
                item
                for item in path.rglob("*")
                if item.is_file()
                and "__pycache__" not in item.parts
                and ".pytest_cache" not in item.parts
                and item.suffix != ".pyc"
            )
    return tuple(sorted(files))


def _policy_result_document(result: PolicyResult) -> dict[str, Any]:
    return {
        "schema_version": "1",
        "paths": [str(path) for path in result.paths],
        "exit_code": result.exit_code,
        "diagnostics": [item.cache_document() for item in result.diagnostics],
        "fingerprint": result.fingerprint,
        "failure_details": result.failure_details,
    }


def _policy_result_from_document(
    document: dict[str, Any],
    project_root: Path,
    execution: Any,
) -> PolicyResult:
    if document.get("schema_version") != "1":
        raise ValueError("unsupported Policy result schema")
    raw_paths = document.get("paths")
    raw_diagnostics = document.get("diagnostics")
    if not isinstance(raw_paths, list) or not isinstance(raw_diagnostics, list):
        raise ValueError("Policy result structure is invalid")
    diagnostics = tuple(
        DiagnosticInstance.from_cache_document(dict(item))
        for item in raw_diagnostics
        if isinstance(item, dict)
    )
    if len(diagnostics) != len(raw_diagnostics):
        raise ValueError("Policy result Diagnostic is invalid")
    fingerprint = str(document.get("fingerprint") or "")
    if fingerprint != fingerprint_value([item.as_dict() for item in diagnostics]):
        raise ValueError("Policy result fingerprint is invalid")
    return PolicyResult(
        paths=tuple(
            path if (path := Path(str(item))).is_absolute() else project_root / path
            for item in raw_paths
        ),
        exit_code=int(document.get("exit_code", 1)),
        diagnostics=diagnostics,
        fingerprint=fingerprint,
        execution=execution,
        failure_details=str(document.get("failure_details") or ""),
    )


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
