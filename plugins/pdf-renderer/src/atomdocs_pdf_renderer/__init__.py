"""Official production PDF renderer plugin for AtomDocs."""

from atomdocs_pdf_renderer.renderer import TARGET_FORMAT, PdfRenderer, compose_pdf

target_format = TARGET_FORMAT
renderer = PdfRenderer()

__all__ = ["PdfRenderer", "TARGET_FORMAT", "compose_pdf", "renderer", "target_format"]
