from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from atomdocs.contracts import PresentationSpec, StyleArchitectureSpec
from atomdocs.errors import PresentationError
from atomdocs.fingerprints import fingerprint_bytes
from atomdocs.presentation_profiles import load_profile


class _Normalizer:
    id = "docx"
    version = "1.0.0a8"


def _qualified_profile(root: Path) -> tuple[PresentationSpec, StyleArchitectureSpec]:
    engineering = root / "engineering"
    engineering.mkdir()
    reference = engineering / "reference.docx"
    template = engineering / "template.docx"
    reference.write_bytes(b"qualified-template")
    template.write_bytes(b"qualified-template")
    (engineering / "content.md").write_text("# Template\n", encoding="utf-8")
    styles = {
        "schema_version": "1",
        "target_format": "docx",
        "registered_styles": {
            "body": {
                "element_types": ["paragraph"],
                "native_id": "Normal",
                "properties": {},
            }
        },
    }
    (root / "styles.yaml").write_text(yaml.safe_dump(styles), encoding="utf-8")
    (root / "bindings.yaml").write_text(
        yaml.safe_dump(
            {"schema_version": "1", "bindings": {"kind:paragraph": "body"}}
        ),
        encoding="utf-8",
    )
    (engineering / "styles.yaml").write_text(
        yaml.safe_dump(styles), encoding="utf-8"
    )
    (engineering / "bindings.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": "1",
                "kind": "element-style-bindings",
                "bindings": {
                    "paragraph-0001": {
                        "kind": "paragraph",
                        "target": "word/document.xml::/w:document/w:body/w:p",
                        "registered_style": "body",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    reference_fingerprint = fingerprint_bytes(reference.read_bytes())
    template_fingerprint = fingerprint_bytes(template.read_bytes())
    (engineering / "inspection.json").write_text(
        json.dumps(
            {
                "schema_version": "1",
                "kind": "template-normalization-inspection",
                "normalizer": {"id": "docx", "version": "1.0.0a8"},
                "source_fingerprint": reference_fingerprint,
                "normalized_fingerprint": template_fingerprint,
                "coverage": {
                    "free_style_element_count": 0,
                    "styled_element_count": 1,
                    "registered_style_count": 1,
                },
            }
        ),
        encoding="utf-8",
    )
    (engineering / "qualification.json").write_text(
        json.dumps(
            {
                "schema_version": "1",
                "kind": "exact-rendering-qualification",
                "normalizer": {"id": "docx", "version": "1.0.0a8"},
                "status": "qualified",
                "exact": True,
                "changed_pixels": 0,
                "reference_pages": 1,
                "candidate_pages": 1,
                "source_fingerprint": reference_fingerprint,
                "normalized_fingerprint": template_fingerprint,
                "environment_fingerprint": "sha256:environment",
            }
        ),
        encoding="utf-8",
    )
    spec = PresentationSpec(
        target_format="docx",
        renderer="docx",
        output=Path("output.docx"),
        style_architecture="docx",
    )
    architecture = StyleArchitectureSpec(
        target_format="docx",
        normalizer="docx",
        registered_styles=Path("styles.yaml"),
        bindings=Path("bindings.yaml"),
        reference=Path("engineering/reference.docx"),
        template=Path("engineering/template.docx"),
        content=Path("engineering/content.md"),
        inspection=Path("engineering/inspection.json"),
        qualification=Path("engineering/qualification.json"),
        normalized_styles=Path("engineering/styles.yaml"),
        native_bindings=Path("engineering/bindings.yaml"),
    )
    return spec, architecture


def test_normalized_profile_requires_complete_current_qualification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "atomdocs.presentation_profiles.load_style_normalizer",
        lambda *args, **kwargs: _Normalizer(),
    )
    spec, architecture = _qualified_profile(tmp_path)

    profile = load_profile("docx", spec, architecture, tmp_path)
    (tmp_path / "engineering" / "template.docx").write_bytes(b"changed")

    assert profile.normalized_style_fingerprint is not None
    with pytest.raises(PresentationError, match="exact qualification does not match"):
        load_profile("docx", spec, architecture, tmp_path)


def test_engineering_content_participates_in_profile_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "atomdocs.presentation_profiles.load_style_normalizer",
        lambda *args, **kwargs: _Normalizer(),
    )
    spec, architecture = _qualified_profile(tmp_path)
    first = load_profile("docx", spec, architecture, tmp_path)

    (tmp_path / "engineering" / "content.md").write_text(
        "# Changed template content\n", encoding="utf-8"
    )
    second = load_profile("docx", spec, architecture, tmp_path)

    assert first.fingerprint != second.fingerprint


def test_normalizer_version_drift_invalidates_qualification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec, architecture = _qualified_profile(tmp_path)

    class NewNormalizer:
        id = "docx"
        version = "1.0.0a9"

    monkeypatch.setattr(
        "atomdocs.presentation_profiles.load_style_normalizer",
        lambda *args, **kwargs: NewNormalizer(),
    )

    with pytest.raises(PresentationError, match="exact qualification does not match"):
        load_profile("docx", spec, architecture, tmp_path)


def test_normalizer_contract_rejects_partial_engineering_assets() -> None:
    with pytest.raises(ValidationError, match="complete engineering assets"):
        StyleArchitectureSpec(
            target_format="docx",
            normalizer="docx",
            registered_styles=Path("styles.yaml"),
            bindings=Path("bindings.yaml"),
        )
