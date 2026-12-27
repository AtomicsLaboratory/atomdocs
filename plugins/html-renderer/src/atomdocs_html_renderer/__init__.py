from .renderer import HtmlRenderer
from atomdocs import TargetFormat

renderer = HtmlRenderer()
format_contract = TargetFormat("html", "text/html", ".html", HtmlRenderer().capabilities)
__all__ = ["HtmlRenderer", "renderer", "format_contract"]
