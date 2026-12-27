"""DOCX implementation of AtomDocs' format-neutral style-normalizer contract."""

from __future__ import annotations

import hashlib
import json
import tempfile
import zipfile
from pathlib import Path

from atomdocs import (
    StyleInspectionRequest,
    StyleInspectionResult,
    StyleNormalizationRequest,
    StyleNormalizationResult,
    StyleVerificationRequest,
    StyleVerificationResult,
)

from atomdocs_docx_renderer.regression_rendering import (
    compare_renders,
    select_regression_renderer,
)
from atomdocs_docx_renderer.template_engineering import engineer_template
from atomdocs_docx_renderer.template_normalization import (
    NORMALIZATION_RULESET_VERSION,
    normalize_docx,
)


class DocxStyleNormalizer:
    id = "docx"
    version = NORMALIZATION_RULESET_VERSION
    source_extensions = frozenset({".docx"})

    def normalize(self, request: StyleNormalizationRequest) -> StyleNormalizationResult:
        engineered = engineer_template(
            request.source,
            request.output,
            renderer_id=request.qualification_backend,
            dpi=request.dpi,
            replace=request.replace,
        )
        assets = (
            ("template", engineered.template),
            ("reference", engineered.reference),
            ("content", engineered.content),
            ("styles", engineered.styles),
            ("bindings", engineered.bindings),
            ("inspection", engineered.inspection),
            ("qualification", engineered.qualification),
        )
        return StyleNormalizationResult(
            schema_version="1",
            normalizer=self.id,
            normalizer_version=self.version,
            source=request.source,
            output=engineered.root,
            assets=assets,
            asset_fingerprints=tuple(
                (
                    name,
                    "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest(),
                )
                for name, path in assets
            ),
            qualification_backend=engineered.renderer,
            qualification_backend_version=engineered.renderer_version,
            dpi=engineered.dpi,
            changed_pixels=engineered.changed_pixels,
            element_count=engineered.normalized.element_count,
            registered_style_count=engineered.normalized.registered_style_count,
            physical_recipe_count=engineered.normalized.physical_recipe_count,
            free_style_element_count=engineered.normalized.free_style_element_count,
            environment_fingerprint=engineered.environment_fingerprint,
            style_domain_fingerprint=(
                "sha256:" + hashlib.sha256(engineered.normalized.styles_yaml).hexdigest()
            ),
        )

    def verify(self, request: StyleVerificationRequest) -> StyleVerificationResult:
        candidate = request.candidate
        if candidate.is_dir():
            candidate = candidate / "template.docx"
        if not request.reference.is_file() or not candidate.is_file():
            raise ValueError("style verification requires reference and candidate DOCX files")
        if request.dpi <= 0:
            raise ValueError("regression DPI must be positive")
        renderer = select_regression_renderer(request.qualification_backend)
        with tempfile.TemporaryDirectory(prefix=".atomdocs-style-verify-") as name:
            root = Path(name)
            reference_render = renderer.render(
                request.reference,
                root / "reference",
                dpi=request.dpi,
            )
            candidate_render = renderer.render(
                candidate,
                root / "candidate",
                dpi=request.dpi,
            )
            if (
                candidate_render.environment_fingerprint
                != reference_render.environment_fingerprint
            ):
                raise ValueError(
                    "style verification environment changed between renders"
                )
            difference = compare_renders(reference_render, candidate_render)
        return StyleVerificationResult(
            schema_version="1",
            normalizer=self.id,
            normalizer_version=self.version,
            reference=request.reference,
            candidate=candidate,
            qualification_backend=renderer.id,
            qualification_backend_version=reference_render.backend_version,
            dpi=request.dpi,
            reference_pages=difference.reference_pages,
            candidate_pages=difference.candidate_pages,
            changed_pixels=difference.changed_pixels,
            exact=difference.exact,
            environment_fingerprint=reference_render.environment_fingerprint,
        )
    def inspect(self, request: StyleInspectionRequest) -> StyleInspectionResult:
        payload = request.source.read_bytes()
        normalized = normalize_docx(payload)
        inspection = json.loads(normalized.inspection_json)
        with zipfile.ZipFile(request.source) as package:
            parts = tuple(sorted(name for name in package.namelist() if not name.endswith("/")))
        return StyleInspectionResult(
            schema_version="1",
            normalizer=self.id,
            normalizer_version=self.version,
            source=request.source,
            source_fingerprint=normalized.source_fingerprint,
            graph_fingerprint=(
                "sha256:" + hashlib.sha256(normalized.inspection_json).hexdigest()
            ),
            package_parts=parts,
            element_count=normalized.element_count,
            free_style_element_count=normalized.source_direct_formatting_element_count,
            coverage=inspection["coverage"],
            style_domain_fingerprint=(
                "sha256:" + hashlib.sha256(normalized.styles_yaml).hexdigest()
            ),
        )
