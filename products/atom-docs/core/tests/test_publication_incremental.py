from __future__ import annotations

import shutil
from pathlib import Path

from atomdocs import build, load_profile, load_renderer, render_target_document


ROOT = Path(__file__).resolve().parents[4]
EXAMPLE = ROOT / "fixtures" / "compiler-project"


def test_target_document_is_persisted_and_reused(tmp_path: Path) -> None:
    project = tmp_path / "project"
    shutil.copytree(
        EXAMPLE,
        project,
        ignore=shutil.ignore_patterns(
            "output", ".atomdocs", ".pytest_cache", "__pycache__"
        ),
    )

    first = build(project, write_artifacts=False)
    second = build(project, write_artifacts=False)

    publication_first = first.incremental_executions[-1]
    publication_second = second.incremental_executions[-1]
    assert publication_first.executed == ("target-document:markdown",)
    assert publication_second.reused == ("target-document:markdown",)
    assert second.targets["markdown"] == first.targets["markdown"]
    assert second.lowerings["markdown"] == first.lowerings["markdown"]


def test_public_sdk_renders_content_without_writing_an_artifact(tmp_path: Path) -> None:
    project = tmp_path / "project"
    shutil.copytree(
        EXAMPLE,
        project,
        ignore=shutil.ignore_patterns(
            "output", ".atomdocs", ".pytest_cache", "__pycache__"
        ),
    )
    result = build(project, write_artifacts=False)
    spec = result.project.manifest.presentations["markdown"]
    profile = load_profile(
        "markdown",
        spec,
        result.project.manifest.style_architectures[spec.style_architecture],
        project,
    )
    renderer = load_renderer(profile.renderer)

    lowered, target = render_target_document(
        result.content,
        profile,
        renderer,
        project,
        (("title", "Runtime publication"),),
    )

    assert target.target_format == "markdown"
    assert target.lowering_fingerprint == lowered.fingerprint
    assert target.publication_metadata == (("title", "Runtime publication"),)
    assert not profile.output.exists()
