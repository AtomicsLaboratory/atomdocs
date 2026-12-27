"""Official reference-template DOCX renderer plugin for AtomDocs."""

from atomdocs_docx_renderer.renderer import DocxRenderer
from atomdocs_docx_renderer.regression_rendering import (
    LibreOfficePdfRenderer,
    PixelDifference,
    RegressionRender,
    RegressionRenderingError,
    WpsPdfRenderer,
    compare_renders,
    regression_renderers,
    select_regression_renderer,
)
from atomdocs_docx_renderer.template_normalization import (
    NormalizedTemplate,
    TemplateNormalizationError,
    audit_normalized_template,
    normalize_docx,
)
from atomdocs_docx_renderer.template_engineering import (
    EngineeredTemplate,
    engineer_template,
)
from atomdocs_docx_renderer.style_normalizer import DocxStyleNormalizer
from atomdocs_docx_renderer.libreoffice_fields import IndexRefreshResult, refresh_docx_indexes


renderer = DocxRenderer()
style_normalizer = DocxStyleNormalizer()

__all__ = [
    "DocxRenderer",
    "DocxStyleNormalizer",
    "EngineeredTemplate",
    "IndexRefreshResult",
    "LibreOfficePdfRenderer",
    "NormalizedTemplate",
    "PixelDifference",
    "RegressionRender",
    "RegressionRenderingError",
    "TemplateNormalizationError",
    "WpsPdfRenderer",
    "compare_renders",
    "engineer_template",
    "audit_normalized_template",
    "normalize_docx",
    "regression_renderers",
    "refresh_docx_indexes",
    "renderer",
    "select_regression_renderer",
    "style_normalizer",
]
