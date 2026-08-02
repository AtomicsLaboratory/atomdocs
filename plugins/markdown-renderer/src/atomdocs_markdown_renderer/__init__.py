"""Official Markdown Presentation backend for AtomDocs."""

from atomdocs_markdown_renderer.renderer import MarkdownRenderer


renderer = MarkdownRenderer()

__all__ = ["MarkdownRenderer", "renderer"]
