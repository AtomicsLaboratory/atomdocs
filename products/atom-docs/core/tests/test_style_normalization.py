from __future__ import annotations

from pathlib import Path

from atomdocs import (
    StyleInspectionRequest,
    StyleInspectionResult,
    StyleNormalizationRequest,
    StyleNormalizationResult,
    StyleVerificationRequest,
    StyleVerificationResult,
    inspect_styles,
    normalize_styles,
    verify_style_normalization,
)


def test_public_style_normalization_api_selects_plugin_by_source_extension(
    tmp_path: Path,
    monkeypatch,
) -> None:
    source = tmp_path / "reference.docx"
    source.write_bytes(b"docx")
    output = tmp_path / "normalized"

    class FakeNormalizer:
        id = "fake-docx"
        version = "test-1"
        source_extensions = frozenset({".docx"})

        def inspect(self, request: StyleInspectionRequest) -> StyleInspectionResult:
            return StyleInspectionResult(
                schema_version="1",
                normalizer=self.id,
                normalizer_version=self.version,
                source=request.source,
                source_fingerprint="sha256:source",
                graph_fingerprint="sha256:graph",
                package_parts=("word/document.xml",),
                element_count=3,
                free_style_element_count=1,
                coverage={"styled_element_count": 3},
                style_domain_fingerprint="sha256:domains",
            )

        def normalize(self, request: StyleNormalizationRequest) -> StyleNormalizationResult:
            return StyleNormalizationResult(
                schema_version="1",
                normalizer=self.id,
                normalizer_version=self.version,
                source=request.source,
                output=request.output,
                assets=(),
                asset_fingerprints=(),
                qualification_backend="exact",
                qualification_backend_version="1",
                dpi=request.dpi,
                changed_pixels=0,
                element_count=3,
                registered_style_count=2,
                physical_recipe_count=1,
                free_style_element_count=0,
                environment_fingerprint="sha256:environment",
                style_domain_fingerprint="sha256:domains",
            )

        def verify(self, request: StyleVerificationRequest) -> StyleVerificationResult:
            return StyleVerificationResult(
                schema_version="1",
                normalizer=self.id,
                normalizer_version=self.version,
                reference=request.reference,
                candidate=request.candidate,
                qualification_backend="exact",
                qualification_backend_version="1",
                dpi=request.dpi,
                reference_pages=1,
                candidate_pages=1,
                changed_pixels=0,
                exact=True,
                environment_fingerprint="sha256:environment",
            )

    class Point:
        name = "fake-docx"

        @staticmethod
        def load():
            return FakeNormalizer()

    monkeypatch.setattr(
        "atomdocs.style_normalization.entry_points",
        lambda *, group: [Point()] if group == "atomdocs.style_normalizers" else [],
    )

    inspection = inspect_styles(source)
    result = normalize_styles(source, output, dpi=192)
    verification = verify_style_normalization(source, source, dpi=192)

    assert result.normalizer == "fake-docx"
    assert result.source == source.resolve()
    assert result.output == output.resolve()
    assert result.dpi == 192
    assert result.changed_pixels == result.free_style_element_count == 0
    assert inspection.free_style_element_count == 1
    assert verification.exact is True
