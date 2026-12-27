"""Static, portable and keyboard-readable HTML publication backend."""
from dataclasses import dataclass
from html import escape
import os
from pathlib import Path
import re

from atomdocs import PresentationError, RenderRequest, TargetDocument, target_document
from markdown_it import MarkdownIt

INLINE = MarkdownIt("commonmark", {"html": False})
CSS = """
:root{color-scheme:light dark;--bg:#f6f8fa;--fg:#17252d;--surface:#fff;--muted:#51616b;--line:#c9d3d9;--accent:#006c69}
@media(prefers-color-scheme:dark){:root{--bg:#121a20;--fg:#e7f0f4;--surface:#1c272f;--muted:#b6c7d0;--line:#4b5d68;--accent:#70d5c2}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.75 system-ui,-apple-system,"PingFang SC",sans-serif}
main{max-width:1180px;margin:auto;padding:36px 30px 80px}h1{font-size:28px;line-height:1.4;margin:46px 0 18px}h1:first-child{margin-top:0}h2{font-size:22px;margin-top:32px}h3{font-size:18px}p{max-width:100ch}a{color:var(--accent);text-underline-offset:3px;overflow-wrap:anywhere}a:focus-visible,summary:focus-visible,.table-scroll:focus-visible{outline:3px solid var(--accent);outline-offset:3px}code{font-size:.9em;overflow-wrap:anywhere}pre{padding:16px;background:var(--surface);white-space:pre-wrap;overflow-wrap:anywhere;border:1px solid var(--line)}
.table-scroll{overflow-x:auto;margin:20px 0;background:var(--surface);border:1px solid var(--line);border-radius:8px}table{border-collapse:collapse;width:100%;font-size:14px}th,td{padding:12px 14px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top;min-width:90px;overflow-wrap:anywhere}th{font-weight:600;color:var(--muted)}tbody tr:last-child td{border-bottom:0}meter{display:block;width:100%;min-width:72px;height:10px;margin-top:5px;accent-color:var(--accent)}.percentage{white-space:nowrap;font-variant-numeric:tabular-nums}details{margin:20px 0}summary{cursor:pointer;font-weight:600;padding:12px 0}img{max-width:100%;height:auto}footer{margin-top:44px;font-size:13px;color:var(--muted)}
@media(max-width:600px){main{padding:20px 16px 48px}h1{font-size:23px}th,td{padding:10px;min-width:80px}.table-scroll{max-width:100%}}
@media(forced-colors:active){meter{forced-color-adjust:auto}a{color:LinkText}}
@media print{body{background:white;color:black}main{max-width:none;padding:0}.table-scroll{overflow:visible;border:0}table{font-size:10px}th,td{min-width:0;padding:5px}a{color:black}summary{display:none}details::details-content{display:block}h1,h2{break-after:avoid}tr{break-inside:avoid}}
"""


def inline(text):
    return INLINE.renderInline(str(text))


def cell(value):
    text = str(value)
    percentage = re.fullmatch(r"(\d+(?:\.\d+)?)%", text)
    if percentage and 0 <= float(percentage[1]) <= 100:
        number = percentage[1]
        return f'<span class="percentage">{escape(text)}</span><meter min="0" max="100" value="{number}" aria-label="{escape(text)}">{escape(text)}</meter>'
    return inline(text)


@dataclass(frozen=True, slots=True)
class HtmlRenderer:
    name: str = "html"
    version: str = "0.1.0a1"
    target_formats: frozenset[str] = frozenset({"html"})
    capabilities: frozenset[str] = frozenset({"document", "heading", "paragraph", "code", "list", "table", "media"})

    def render(self, request: RenderRequest) -> TargetDocument:
        if request.profile.template is not None:
            raise PresentationError("HTML Profile uses registered styles, without a binary template")
        assert request.lowered is not None
        parts = []
        for block in request.content.blocks:
            physical = request.lowered.block(block.id).physical_style
            expected = {"heading": "heading", "paragraph": "p", "code": "pre", "unordered_list": "ul", "ordered_list": "ol", "table": "table", "media": "img"}
            if physical != expected.get(block.kind):
                raise PresentationError(f"HTML style {physical!r} cannot render {block.kind}")
            if block.kind == "heading":
                depth = min(max(block.depth, 1), 6)
                parts.append(f'<h{depth} id="{escape(block.id, quote=True)}">{inline(block.text)}</h{depth}>')
            elif block.kind == "paragraph":
                parts.append(f"<p>{inline(block.text)}</p>")
            elif block.kind == "code":
                parts.append(f"<pre><code>{escape(block.text)}</code></pre>")
            elif block.kind in {"unordered_list", "ordered_list"}:
                tag = expected[block.kind]
                parts.append(f"<{tag}>" + "".join(f"<li>{inline(x)}</li>" for x in block.items) + f"</{tag}>")
            elif block.kind == "table":
                if not block.rows:
                    raise PresentationError("HTML table requires a header")
                head, *rows = block.rows
                table = '<div class="table-scroll" role="region" tabindex="0" aria-label="数据表"><table><thead><tr>'
                table += "".join(f'<th scope="col">{inline(x)}</th>' for x in head) + '</tr></thead><tbody>'
                table += "".join("<tr>" + "".join(f"<td>{cell(x)}</td>" for x in row) + "</tr>" for row in rows)
                table += "</tbody></table></div>"
                if len(rows) > 24:
                    table = f"<details open><summary>逐项记录 · {len(rows)} 行</summary>{table}</details>"
                parts.append(table)
            elif block.kind == "media":
                resource = request.content.resource(block.resource_id)
                relative = Path(os.path.relpath(resource.path, request.profile.output.parent)).as_posix()
                parts.append(f'<img src="{escape(relative, quote=True)}" alt="{escape(block.alt_text, quote=True)}">')
        content = '\n'.join(parts)
        title = next((b.text for b in request.content.blocks if b.kind == "heading"), "实验报告")
        document = '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        document += '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; img-src \'self\' data:; base-uri \'none\'">'
        document += f'<title>{escape(title)}</title><style>{CSS}</style></head><body><main>{content}</main></body></html>'
        return target_document("html", "html5", document.encode("utf-8"), request.lowered.fingerprint, request.publication_metadata)
