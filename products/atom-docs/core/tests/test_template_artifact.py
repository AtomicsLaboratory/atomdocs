from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from atomdocs.content_templates import load_template
from atomdocs.contracts import ContentSpec
from atomdocs.template_artifact import (
    template_artifact_document,
    template_from_artifact,
)


def content_spec(source: str) -> ContentSpec:
    return ContentSpec.model_validate(
        {
            "entry_draft": "document",
            "drafts": {
                "document": {
                    "title": "Document",
                    "source": source,
                }
            },
        }
    )


def test_template_artifact_round_trips_every_definition_field(tmp_path: Path) -> None:
    source = tmp_path / "content.md"
    source.write_text(
        "<!-- atomdocs: id=title role=document-title -->\n"
        "# Document\n\n"
        "<!-- atomdocs: id=diagram role=architecture -->\n"
        "![Architecture](diagram.svg)\n",
        encoding="utf-8",
    )
    template = load_template(content_spec("content.md"), tmp_path, ())

    restored = template_from_artifact(template_artifact_document(template))

    assert restored == template


def test_template_parser_is_reused_and_invalidated_by_source_fingerprint(
    tmp_path: Path,
) -> None:
    source = tmp_path / "content.md"
    source.write_text("# First\n", encoding="utf-8")
    spec = content_spec("content.md")

    with patch(
        "atomdocs.content_templates._load_template_uncached",
        wraps=__import__(
            "atomdocs.content_templates",
            fromlist=["_load_template_uncached"],
        )._load_template_uncached,
    ) as parser:
        first = load_template(spec, tmp_path, ())
        second = load_template(spec, tmp_path, ())
        source.write_text("# Second\n", encoding="utf-8")
        third = load_template(spec, tmp_path, ())

    assert parser.call_count == 2
    assert second == first
    assert third.version != first.version
    assert third.graph.nodes[1].text == "Second"
