from __future__ import annotations

import ast
import json
import shutil
from types import SimpleNamespace
from pathlib import Path

import pytest
import yaml

from atomdocs_cli.cli import main


ROOT = Path(__file__).resolve().parents[4]
EXAMPLE = ROOT / "fixtures" / "compiler-project"


def test_cli_imports_only_the_public_core_package() -> None:
    source_path = ROOT / "products" / "atom-docs" / "cli" / "src" / "atomdocs_cli" / "cli.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))

    core_imports = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module is not None
        and node.module.startswith("atomdocs")
    }
    assert core_imports == {"atomdocs"}


def test_cli_builds_project_through_public_core_api(
    tmp_path: Path,
    capsys,
) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("output"))

    exit_code = main(["build", str(project)])

    captured = capsys.readouterr()
    artifact = project / "output" / "report.md"
    assert exit_code == 0
    assert captured.out.rstrip().endswith(f"Built markdown: {artifact}")
    assert artifact.is_file()


def test_cli_selects_draft_channel_and_profiles(
    tmp_path: Path,
    capsys,
) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("output"))
    manifest_path = project / "atomdocs.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["presentations"]["review"] = {
        **manifest["presentations"]["markdown"],
        "output": "output/review.md",
    }
    manifest["channels"] = {
        "formal-review": {
            "presentations": ["review"],
            "default": "review",
        }
    }
    manifest_path.write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    exit_code = main(
        [
            "build",
            "--draft",
            "document",
            "--channel",
            "formal-review",
            "--profile",
            "review",
            "--json",
            str(project),
        ]
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload["selection"] == {
        "draft_id": "document",
        "channel_id": "formal-review",
        "profile_ids": ["review"],
    }
    assert [profile["id"] for profile in payload["profiles"]] == ["review"]
    assert (project / "output" / "review.md").is_file()
    assert not (project / "output" / "report.md").exists()


def test_cli_maps_core_failure_to_exit_code_one(
    tmp_path: Path,
    capsys,
) -> None:
    exit_code = main(["build", str(tmp_path)])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "project manifest not found" in captured.err


def test_cli_reports_distribution_version(capsys) -> None:
    with pytest.raises(SystemExit) as exit_result:
        main(["--version"])

    captured = capsys.readouterr()
    assert exit_result.value.code == 0
    assert captured.out.strip() == "atomdocs 1.0.0a4"


def test_cli_normalizes_style_through_public_core_api(
    tmp_path: Path,
    capsys,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "reference.docx"
    source.write_bytes(b"docx")
    output = tmp_path / "normalized"
    monkeypatch.setattr(
        "atomdocs_cli.style_normalization.normalize_styles",
        lambda *args, **kwargs: SimpleNamespace(
            normalizer="docx",
            normalizer_version="1.0.0a8",
            source=source,
            output=output,
            qualification_backend="wps-pdf",
            qualification_backend_version="12.1",
            dpi=144,
            changed_pixels=0,
            element_count=621,
            registered_style_count=161,
            physical_recipe_count=113,
                free_style_element_count=0,
                environment_fingerprint="sha256:environment",
                style_domain_fingerprint="sha256:styles",
                assets=(("template", output / "template.docx"),),
                asset_fingerprints=(("template", "sha256:template"),),
        ),
    )

    exit_code = main(
        ["style", "normalize", str(source), "-o", str(output), "--json"]
    )

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload["command"] == "style.normalize"
    assert payload["normalizer"] == {"id": "docx", "version": "1.0.0a8"}
    assert payload["renderer"]["id"] == "wps-pdf"
    assert payload["changed_pixels"] == 0
    assert payload["free_style_element_count"] == 0


def test_cli_inspects_styles_through_public_core_api(
    tmp_path: Path,
    capsys,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "reference.docx"
    source.write_bytes(b"docx")
    monkeypatch.setattr(
        "atomdocs_cli.style_normalization.inspect_styles",
        lambda *args, **kwargs: SimpleNamespace(
            normalizer="docx",
            normalizer_version="1.0.0a8",
            source=source,
            source_fingerprint="sha256:source",
                graph_fingerprint="sha256:graph",
                style_domain_fingerprint="sha256:styles",
                package_parts=("word/document.xml",),
                element_count=8,
                free_style_element_count=3,
                coverage={"styled_element_count": 8},
            diagnostics=(),
        ),
    )

    assert main(["style", "inspect", str(source), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "style.inspect"
    assert payload["normalizer"] == {"id": "docx", "version": "1.0.0a8"}
    assert payload["graph_fingerprint"] == "sha256:graph"
    assert payload["free_style_element_count"] == 3


def test_cli_verifies_styles_through_public_core_api(
    tmp_path: Path,
    capsys,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reference = tmp_path / "reference.docx"
    candidate = tmp_path / "candidate.docx"
    monkeypatch.setattr(
        "atomdocs_cli.style_normalization.verify_style_normalization",
        lambda *args, **kwargs: SimpleNamespace(
            normalizer="docx",
            normalizer_version="1.0.0a8",
            reference=reference,
            candidate=candidate,
            qualification_backend="wps-pdf",
            qualification_backend_version="12.1",
            dpi=144,
            reference_pages=2,
            candidate_pages=2,
                changed_pixels=0,
                exact=True,
                environment_fingerprint="sha256:environment",
        ),
    )

    assert main(
        ["style", "verify", str(reference), str(candidate), "--json"]
    ) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["command"] == "style.verify"
    assert payload["normalizer"] == {"id": "docx", "version": "1.0.0a8"}
    assert payload["exact"] is True
    assert payload["changed_pixels"] == 0


def test_cli_validate_renders_without_writing_artifact(
    tmp_path: Path,
    capsys,
) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("output"))

    exit_code = main(["validate", str(project)])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out.startswith("Validated markdown: markdown (sha256:")
    assert not (project / "output" / "report.md").exists()


def test_cli_validate_defaults_to_current_directory(
    tmp_path: Path,
    capsys,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("output"))
    monkeypatch.chdir(project)

    exit_code = main(["validate"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.out.startswith("Validated markdown: markdown (sha256:")
    assert not (project / "output" / "report.md").exists()


def test_cli_build_dry_run_preserves_existing_artifact(
    tmp_path: Path,
    capsys,
) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("output"))
    artifact = project / "output" / "report.md"
    artifact.parent.mkdir()
    artifact.write_text("existing artifact\n", encoding="utf-8")

    exit_code = main(["build", "--dry-run", str(project)])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "Validated markdown" in captured.out
    assert artifact.read_text(encoding="utf-8") == "existing artifact\n"


@pytest.mark.parametrize(
    ("arguments", "command", "dry_run", "has_artifact"),
    [
        (["build"], "build", False, True),
        (["validate"], "validate", True, False),
        (["build", "--dry-run"], "build", True, False),
    ],
)
def test_cli_json_success_is_one_versioned_machine_readable_result(
    tmp_path: Path,
    capsys,
    arguments: list[str],
    command: str,
    dry_run: bool,
    has_artifact: bool,
) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("output"))

    exit_code = main([*arguments, "--json", str(project)])

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert exit_code == 0
    assert captured.err == ""
    assert payload["schema_version"] == "1"
    assert payload["command"] == command
    assert payload["status"] == "succeeded"
    assert payload["dry_run"] is dry_run
    assert payload["profiles"][0]["id"] == "markdown"
    assert payload["profiles"][0]["target_format"] == "markdown"
    assert payload["profiles"][0]["target_document"]["fingerprint"].startswith(
        "sha256:"
    )
    assert (payload["profiles"][0]["artifact"] is not None) is has_artifact
    if has_artifact:
        artifact = Path(payload["profiles"][0]["artifact"]["path"])
        assert artifact.is_file()
        assert artifact == project / "output" / "report.md"
    else:
        assert not (project / "output" / "report.md").exists()


def test_cli_validate_and_build_dry_run_produce_the_same_targets(
    tmp_path: Path,
    capsys,
) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("output"))

    validate_exit = main(["validate", "--json", str(project)])
    validate_payload = json.loads(capsys.readouterr().out)
    build_exit = main(["build", "--dry-run", "--json", str(project)])
    build_payload = json.loads(capsys.readouterr().out)

    assert validate_exit == build_exit == 0
    assert validate_payload["profiles"] == build_payload["profiles"]
    assert not (project / "output" / "report.md").exists()


def test_cli_json_reports_every_profile(
    tmp_path: Path,
    capsys,
) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("output"))
    manifest_path = project / "atomdocs.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["presentations"]["secondary"] = {
        **manifest["presentations"]["markdown"],
        "output": "output/secondary.md",
    }
    manifest_path.write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    exit_code = main(["validate", "--json", str(project)])

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert [profile["id"] for profile in payload["profiles"]] == [
        "markdown",
        "secondary",
    ]
    assert all(profile["artifact"] is None for profile in payload["profiles"])
    assert not (project / "output").exists()


def test_cli_json_failure_contains_structured_diagnostic(
    tmp_path: Path,
    capsys,
) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("output"))
    record_path = project / "data" / "project.yaml"
    record = yaml.safe_load(record_path.read_text(encoding="utf-8"))
    record["budget"] = 120
    record_path.write_text(
        yaml.safe_dump(record, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    exit_code = main(["validate", "--json", str(project)])

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert exit_code == 1
    assert captured.err == ""
    assert payload["status"] == "failed"
    assert payload["dry_run"] is True
    assert payload["diagnostic"]["schema_version"] == "2"
    assert payload["diagnostic"]["code"] == "QG-DATA-CLASS"
    assert payload["diagnostic"]["category"] == "RecordError"
    assert payload["diagnostic"]["layer"] == "data"
    assert payload["diagnostic"]["severity"] == "error"
    assert payload["diagnostic"]["id"].startswith("QG-DATA-CLASS:")
    assert payload["diagnostic"]["fingerprint"].startswith("sha256:")
    assert "does not satisfy class" in payload["diagnostic"]["message"]


def test_cli_json_policy_failure_is_one_diagnostic_without_pytest_output_leak(
    tmp_path: Path,
    capsys,
) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("output"))
    policy_path = project / "policy.yaml"
    policy = yaml.safe_load(policy_path.read_text(encoding="utf-8"))
    policy["budget"]["maximum"] = 70
    policy_path.write_text(
        yaml.safe_dump(policy, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    exit_code = main(["validate", "--json", str(project)])

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert exit_code == 1
    assert captured.err == ""
    assert captured.out.count("\n") == 1
    assert payload["diagnostic"]["code"] == "QG-CONTENT-POLICY"
    assert payload["diagnostic"]["category"] == "PolicyError"
    assert payload["diagnostic"]["layer"] == "composition"
    assert "pytest Policy failed" in payload["diagnostic"]["message"]
    assert "1 failed" in payload["diagnostic"]["message"]
    assert not (project / "output" / "report.md").exists()


def test_cli_human_failure_locates_gate_and_layer(
    tmp_path: Path,
    capsys,
) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("output"))
    record_path = project / "data" / "project.yaml"
    record = yaml.safe_load(record_path.read_text(encoding="utf-8"))
    record["budget"] = 120
    record_path.write_text(
        yaml.safe_dump(record, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    exit_code = main(["validate", str(project)])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    assert "ERROR [QG-DATA-CLASS] layer=data" in captured.err
