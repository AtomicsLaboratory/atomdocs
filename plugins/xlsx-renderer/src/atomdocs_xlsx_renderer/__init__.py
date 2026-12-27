"""Official production Excel (XLSX) renderer plugin for AtomDocs."""

from atomdocs_xlsx_renderer.renderer import TARGET_FORMAT, XlsxRenderer

target_format = TARGET_FORMAT
renderer = XlsxRenderer()

__all__ = ["TARGET_FORMAT", "XlsxRenderer", "renderer", "target_format"]
