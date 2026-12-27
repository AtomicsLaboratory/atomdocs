from __future__ import annotations

import shutil
from pathlib import Path

from atomdocs import RenderRequest, build
from atomdocs.presentation import load_profile
from atomdocs_markdown_renderer import renderer


ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = ROOT / "fixtures" / "compiler-project"


def test_markdown_backend_builds_target_aware_artifact(tmp_path: Path) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("output"))

    result = build(project)

    artifact = result.artifacts["markdown"]
    assert artifact.target_format == "markdown"
    assert artifact.renderer == "markdown"
    assert artifact.content_fingerprint == result.content.fingerprint
    assert artifact.path.read_text(encoding="utf-8").startswith(
        "# 本地优先文档工程示例"
    )

    profile = load_profile(
        "markdown",
        result.project.manifest.presentations["markdown"],
        result.project.manifest.style_architectures["markdown"],
        project,
    )
    chunks = tuple(
        renderer.render_stream(RenderRequest(result.content, profile, project))
    )
    assert len(chunks) == len(result.content.blocks) + 1
    assert chunks[0].startswith(b"# ")
    assert b"".join(chunks) == result.targets["markdown"].payload


def test_markdown_backend_preserves_code_block_language(tmp_path: Path) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("output"))
    template = project / "drafts" / "document" / "content.md"
    template.write_text(
        template.read_text(encoding="utf-8")
        + '\n```yaml\nid: "budget:approved"\nvalue: 335\n```\n',
        encoding="utf-8",
    )

    result = build(project)

    code = next(block for block in result.content.blocks if block.kind == "code")
    assert code.language == "yaml"
    assert code.text == 'id: "budget:approved"\nvalue: 335'
    assert '```yaml\nid: "budget:approved"\nvalue: 335\n```' in result.artifacts[
        "markdown"
    ].path.read_text(encoding="utf-8")


def test_markdown_backend_escapes_table_cells() -> None:
    from atomdocs_markdown_renderer.renderer import _row

    assert _row(("A|B", "first\nsecond", r"C:\\data")) == (
        r"| A\|B | first second | C:\\\\data |"
    )
