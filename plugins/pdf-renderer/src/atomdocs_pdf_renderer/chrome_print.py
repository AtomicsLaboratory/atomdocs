"""Publication-grade A4 paged HTML + Google Chrome headless PDF backend."""

from __future__ import annotations

import base64
from html import escape
from importlib.metadata import distribution
import os
import sys
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any

from atomdocs import Block, PresentationError, RenderRequest
from atomdocs_docx_renderer.ooxml_inline import (
    InlineContext,
    build_inline_context,
    tokenize_inline,
)


_CHROME_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
)


def find_chrome_executable() -> str | None:
    env_bin = os.environ.get("ATOMDOCS_CHROME", "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin
    for candidate in _CHROME_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    for name in ("google-chrome", "google-chrome-stable", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    return None


def render_pdf_via_chrome(request: RenderRequest) -> bytes:
    """Compile Content into A4 paged print HTML and render to PDF via Google Chrome headless."""

    chrome = find_chrome_executable()
    if chrome is None:
        raise PresentationError(
            "Google Chrome executable not found (set ATOMDOCS_CHROME or install Google Chrome)"
        )
    html_doc = build_print_html(request)
    with tempfile.TemporaryDirectory(prefix="atomdocs-chrome-pdf-") as raw:
        work = Path(raw)
        profile_dir = work / "chrome-profile"
        profile_dir.mkdir()
        html_path = work / "report.html"
        pdf_path = work / "report.pdf"
        html_path.write_text(html_doc, encoding="utf-8")

        # Minimal Linux hosts may lack CJK fonts. Expose the renderer’s
        # bundled Noto fonts only to this Chrome process.
        env = os.environ.copy()
        if sys.platform == "linux" and not env.get("FONTCONFIG_FILE"):
            fonts = distribution("mpl-font").locate_file("mpl_font/fonts/noto")
            config = work / "fonts.conf"
            config.write_text(
                '<fontconfig><include ignore_missing="yes">/etc/fonts/fonts.conf</include>'
                f'<dir>{escape(str(fonts))}</dir></fontconfig>',
                encoding="utf-8",
            )
            env["FONTCONFIG_FILE"] = str(config)

        completed = subprocess.run(
            [
                chrome,
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--disable-dev-shm-usage",
                f"--user-data-dir={profile_dir}",
                f"--print-to-pdf={pdf_path}",
                "--no-pdf-header-footer",
                html_path.as_uri(),
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if not pdf_path.is_file() or pdf_path.stat().st_size == 0:
            raise PresentationError(
                f"Google Chrome PDF export failed ({completed.returncode}): "
                f"{completed.stderr.strip() or completed.stdout.strip()}"
            )
        return pdf_path.read_bytes()


def build_print_html(request: RenderRequest) -> str:
    """Build a design-institute grade A4 paged-media HTML document from AtomDocs Content."""

    blocks = request.content.blocks
    phys_props: dict[str, dict[str, Any]] = {}
    if request.lowered is not None:
        for lowered_block in request.lowered.blocks:
            if lowered_block.physical_properties:
                phys_props[lowered_block.id] = dict(lowered_block.physical_properties)

    inline_ctx = build_inline_context(blocks, phys_props)

    # Separate front-matter native-slot blocks if present (standard telecom feasibility layout)
    front_ids = {
        "cover-project-name",
        "cover-report-type",
        "cover-design-org",
        "flyleaf-project-name",
        "flyleaf-report-type",
        "header-toc",
        "header-body",
        "signoff-table",
    }
    front_map: dict[str, Block] = {b.id: b for b in blocks if b.id in front_ids}
    body_blocks = tuple(b for b in blocks if b.id not in front_ids)

    header_title = (
        _block_text(front_map.get("header-body"))
        or _block_text(front_map.get("cover-project-name"))
        or _first_heading(body_blocks)
        or "可行性研究报告"
    )
    toc_header = _block_text(front_map.get("header-toc")) or header_title

    parts: list[str] = []

    # 1. Cover page
    if "cover-project-name" in front_map or "cover-report-type" in front_map:
        proj_name = _block_text(front_map.get("cover-project-name")) or header_title
        rep_type = _block_text(front_map.get("cover-report-type")) or "可行性研究报告"
        design_org = _block_text(front_map.get("cover-design-org"))
        parts.append(
            "<section class='cover-page'>"
            "<div class='cover-top-bar'></div>"
            "<div class='cover-center'>"
            f"<div class='cover-title'>{escape(proj_name)}</div>"
            f"<div class='cover-subtitle'>{escape(rep_type)}</div>"
            "</div>"
            f"<div class='cover-footer'>{escape(design_org)}</div>"
            "</section>"
        )

    # 2. Flyleaf & signoff page
    if "signoff-table" in front_map or "flyleaf-project-name" in front_map:
        fly_name = _block_text(front_map.get("flyleaf-project-name")) or _block_text(
            front_map.get("cover-project-name")
        )
        fly_type = _block_text(front_map.get("flyleaf-report-type")) or _block_text(
            front_map.get("cover-report-type")
        )
        signoff_html = ""
        if "signoff-table" in front_map:
            signoff_html = _render_signoff_table(front_map["signoff-table"])
        parts.append(
            "<section class='flyleaf-page'>"
            "<div class='flyleaf-header'>"
            f"<div class='flyleaf-title'>{escape(fly_name)}</div>"
            f"<div class='flyleaf-subtitle'>{escape(fly_type)}</div>"
            "</div>"
            f"{signoff_html}"
            "</section>"
        )

    # 3. Auto TOC page
    toc_entries = [b for b in body_blocks if b.kind == "heading" and 1 <= b.depth <= 3]
    if len(toc_entries) >= 3:
        toc_items: list[str] = []
        h_counters = [0, 0, 0]
        for h in toc_entries:
            lvl = h.depth
            h_counters[lvl - 1] += 1
            for reset_i in range(lvl, 3):
                h_counters[reset_i] = 0
            num_prefix = ".".join(str(x) for x in h_counters[:lvl])
            text = _strip_leading_number(h.text.strip()) if _has_leading_number(h.text.strip()) else h.text.strip()
            display = h.text.strip() if _has_leading_number(h.text.strip()) else f"{num_prefix}  {text}"
            toc_items.append(
                f"<li class='toc-l{lvl}'><a href='#{escape(h.id, quote=True)}'>{escape(display)}</a></li>"
            )
        parts.append(
            "<section class='toc-page'>"
            "<div class='toc-heading'>目　　录</div>"
            "<ul class='toc-list'>"
            + "".join(toc_items)
            + "</ul></section>"
        )

    # 4. Main body content (with heading numbers & optional landscape blocks)
    h_nums = [0, 0, 0, 0, 0, 0]
    body_html: list[str] = []
    idx = 0
    while idx < len(body_blocks):
        block = body_blocks[idx]
        props = phys_props.get(block.id, {})
        is_landscape = _is_landscape_block(props)
        rendered = _render_block(
            block,
            request=request,
            props=props,
            inline_ctx=inline_ctx,
            h_nums=h_nums,
        )
        # Keep figure + following caption together
        if (
            block.kind == "media"
            and idx + 1 < len(body_blocks)
            and body_blocks[idx + 1].kind == "paragraph"
            and (
                body_blocks[idx + 1].role == "caption"
                or body_blocks[idx + 1].text.strip().startswith("图")
            )
        ):
            cap_block = body_blocks[idx + 1]
            cap_html = _render_block(
                cap_block,
                request=request,
                props=phys_props.get(cap_block.id, {}),
                inline_ctx=inline_ctx,
                h_nums=h_nums,
            )
            rendered = f"<figure class='figure-group'>{rendered}{cap_html}</figure>"
            idx += 1

        if is_landscape:
            body_html.append(f"<div class='landscape-block'>{rendered}</div>")
        else:
            body_html.append(rendered)
        idx += 1

    parts.append("<main class='report-body'>" + "\n".join(body_html) + "</main>")

    css = _build_css(header_title=header_title, toc_header=toc_header)
    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        f"<title>{escape(header_title)}</title>"
        f"<style>{css}</style>"
        "</head><body>"
        + "\n".join(parts)
        + "</body></html>"
    )


def _render_block(
    block: Block,
    *,
    request: RenderRequest,
    props: dict[str, Any],
    inline_ctx: InlineContext,
    h_nums: list[int],
) -> str:
    auto_num = props.get("auto_number") if isinstance(props.get("auto_number"), dict) else None
    auto_prefix_html = ""
    if auto_num and auto_num.get("sequence"):
        seq_name = str(auto_num["sequence"]).strip()
        prefix = str(auto_num.get("prefix", f"{seq_name} "))
        sep = str(auto_num.get("separator", " "))
        seq_val = inline_ctx.next_seq(seq_name)
        auto_prefix_html = f"{escape(prefix)}{seq_val}{escape(sep)}"

    if block.kind == "heading":
        lvl = max(1, min(6, block.depth or 1))
        h_nums[lvl - 1] += 1
        for i in range(lvl, 6):
            h_nums[i] = 0
        raw_text = block.text.strip()
        if _has_leading_number(raw_text):
            heading_inner = _render_inline_html(raw_text, inline_ctx)
        else:
            num_str = ".".join(str(x) for x in h_nums[:lvl])
            heading_inner = f"<span class='sec-num'>{num_str}</span> {_render_inline_html(raw_text, inline_ctx)}"
        cls = "chapter-h1" if lvl == 1 and h_nums[0] > 1 else ""
        return f"<h{lvl} id='{escape(block.id, quote=True)}' class='{cls}'>{auto_prefix_html}{heading_inner}</h{lvl}>"

    if block.kind == "paragraph":
        is_caption = block.role == "caption" or bool(
            re.match(r"^(?:图|表)\s*[\d一二三四五六七八九十\-–—.]+", block.text.strip())
        )
        cls = "caption" if is_caption else "body-p"
        inner = _render_inline_html(block.text, inline_ctx)
        return f"<p id='{escape(block.id, quote=True)}' class='{cls}'>{auto_prefix_html}{inner}</p>"

    if block.kind == "code":
        return f"<pre class='code-block'><code>{escape(block.text)}</code></pre>"

    if block.kind in {"unordered_list", "ordered_list"}:
        tag = "ul" if block.kind == "unordered_list" else "ol"
        lis = []
        for item in block.items:
            stripped = item.lstrip(" \t")
            indent = len(item) - len(stripped)
            lvl_cls = f" class='list-l{min(3, indent // 2)}'" if indent >= 2 else ""
            lis.append(f"<li{lvl_cls}>{_render_inline_html(stripped, inline_ctx)}</li>")
        return f"<{tag} class='report-list'>{''.join(lis)}</{tag}>"

    if block.kind == "table":
        if not block.rows:
            return ""
        header = block.rows[0]
        body = block.rows[1:]
        col_count = len(header)
        compact_cls = " compact-table" if col_count >= 7 else ""
        head_html = "<tr>" + "".join(
            f"<th>{_render_inline_html(c, inline_ctx)}</th>" for c in header
        ) + "</tr>"
        rows_html = []
        for row in body:
            first_clean = row[0].strip() if row else ""
            is_sum = any(k in first_clean for k in ("合计", "总计", "小计", "总投资"))
            tr_cls = " class='summary-row'" if is_sum else ""
            tds = []
            for c in row:
                val = c.strip()
                num_cls = " class='num-cell'" if re.fullmatch(r"[+-]?[\d,]+(?:\.\d+)?%?", val) else ""
                tds.append(f"<td{num_cls}>{_render_inline_html(c, inline_ctx)}</td>")
            rows_html.append(f"<tr{tr_cls}>{''.join(tds)}</tr>")
        return (
            f"<table class='report-table{compact_cls}'>"
            f"<thead>{head_html}</thead>"
            f"<tbody>{''.join(rows_html)}</tbody>"
            "</table>"
        )

    if block.kind == "media":
        if block.resource_id is None:
            return ""
        resource = request.content.resource(block.resource_id)
        data = resource.path.read_bytes()
        mime = resource.media_type or "image/png"
        b64 = base64.b64encode(data).decode("ascii")
        return (
            f"<div class='media-wrap'>"
            f"<img src='data:{escape(mime, quote=True)};base64,{b64}' "
            f"alt='{escape(block.alt_text, quote=True)}'>"
            "</div>"
        )

    return ""


def _render_signoff_table(block: Block) -> str:
    rows_html = []
    footer_lines = []
    for row in block.rows:
        left = row[0].strip() if len(row) > 0 else ""
        right = row[1].strip() if len(row) > 1 else ""
        if not left and not right:
            continue
        if left.startswith(("建设单位", "设计单位")) or re.search(r"二〇|20\d{2}\s*年", left):
            footer_lines.append(left)
        else:
            rows_html.append(
                f"<tr><td class='sign-label'>{escape(left)}</td>"
                f"<td class='sign-val'>{escape(right)}</td></tr>"
            )
    footer_html = "".join(f"<div class='flyleaf-meta-line'>{escape(line)}</div>" for line in footer_lines)
    return (
        f"<table class='signoff-table'><tbody>{''.join(rows_html)}</tbody></table>"
        f"<div class='flyleaf-footer'>{footer_html}</div>"
    )


def _render_inline_html(text: str, ctx: InlineContext) -> str:
    out: list[str] = []
    for tok in tokenize_inline(text):
        if tok.kind == "seq":
            out.append(str(ctx.next_seq(tok.field_target)))
        elif tok.kind == "ref":
            label = ctx.ref_labels.get(tok.field_target, tok.field_target)
            out.append(f"<a class='xref' href='#{escape(tok.field_target, quote=True)}'>{escape(label)}</a>")
        else:
            chunk = escape(tok.text).replace("\n", "<br>")
            if tok.code:
                chunk = f"<code>{chunk}</code>"
            if tok.bold:
                chunk = f"<strong>{chunk}</strong>"
            if tok.italic:
                chunk = f"<em>{chunk}</em>"
            if tok.vert_align == "superscript":
                chunk = f"<sup>{chunk}</sup>"
            elif tok.vert_align == "subscript":
                chunk = f"<sub>{chunk}</sub>"
            out.append(chunk)
    return "".join(out)


def _block_text(block: Block | None) -> str:
    if block is None:
        return ""
    return block.text.strip()


def _first_heading(blocks: tuple[Block, ...]) -> str:
    for b in blocks:
        if b.kind == "heading" and b.text.strip():
            return b.text.strip()
    return ""


def _has_leading_number(text: str) -> bool:
    return bool(re.match(r"^(?:\d+(?:\.\d+)*|第[一二三四五六七八九十百]+[章节]|附件\s*\d+)", text))


def _strip_leading_number(text: str) -> str:
    return re.sub(r"^\d+(?:\.\d+)*\s*", "", text)


def _is_landscape_block(props: dict[str, Any]) -> bool:
    if str(props.get("orientation", "")).lower() == "landscape":
        return True
    section = props.get("section")
    return isinstance(section, dict) and str(section.get("orientation", "")).lower() == "landscape"


def _css_string(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def _build_css(*, header_title: str, toc_header: str) -> str:
    hdr = _css_string(header_title)
    toc_hdr = _css_string(toc_header)
    return f"""
@page {{
  size: A4 portrait;
  margin: 25mm 22mm 24mm 22mm;
  @top-center {{
    content: "{hdr}";
    font-family: "Songti SC", "STSong", "Noto Serif CJK SC", "PingFang SC", serif;
    font-size: 9pt;
    color: #555;
    border-bottom: 0.6pt solid #888;
    width: 100%;
    padding-bottom: 4pt;
    margin-bottom: 8pt;
  }}
  @bottom-center {{
    content: "第 " counter(page) " 页";
    font-family: "Songti SC", "STSong", "PingFang SC", serif;
    font-size: 9pt;
    color: #555;
  }}
}}
@page cover {{
  margin: 25mm 25mm;
  @top-center {{ content: none; }}
  @bottom-center {{ content: none; }}
}}
@page toc {{
  @top-center {{
    content: "{toc_hdr}";
    font-family: "Songti SC", "STSong", "PingFang SC", serif;
    font-size: 9pt;
    color: #555;
    border-bottom: 0.6pt solid #888;
    width: 100%;
    padding-bottom: 4pt;
  }}
  @bottom-center {{
    content: counter(page, upper-roman);
    font-size: 9pt;
    color: #555;
  }}
}}
@page landscape_page {{
  size: A4 landscape;
  margin: 20mm 18mm 20mm 18mm;
}}

* {{ box-sizing: border-box; }}
body {{
  margin: 0;
  color: #1a1a1a;
  font-family: "Songti SC", "STSong", "SimSun", "Noto Serif CJK SC", "PingFang SC", serif;
  font-size: 10.5pt;
  line-height: 1.72;
}}

.cover-page {{
  page: cover;
  break-after: page;
  min-height: 240mm;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  text-align: center;
  padding: 18mm 8mm 10mm 8mm;
}}
.cover-top-bar {{
  height: 4pt;
  background: linear-gradient(90deg, #1b4965 0%, #2c7da0 100%);
  margin-bottom: 24mm;
}}
.cover-title {{
  font-family: "PingFang SC", "STHeiti", "Heiti SC", "Noto Sans CJK SC", sans-serif;
  font-size: 22pt;
  font-weight: 700;
  line-height: 1.45;
  color: #111;
  margin-bottom: 14mm;
}}
.cover-subtitle {{
  font-family: "PingFang SC", "STHeiti", "Heiti SC", sans-serif;
  font-size: 18pt;
  font-weight: 600;
  letter-spacing: 3pt;
  color: #1b4965;
}}
.cover-footer {{
  font-family: "PingFang SC", "STHeiti", sans-serif;
  font-size: 13pt;
  font-weight: 500;
  color: #222;
  margin-top: 30mm;
}}

.flyleaf-page {{
  page: cover;
  break-after: page;
  min-height: 240mm;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  padding: 12mm 8mm;
}}
.flyleaf-header {{
  text-align: center;
  margin-bottom: 14mm;
}}
.flyleaf-title {{
  font-family: "PingFang SC", "STHeiti", sans-serif;
  font-size: 17pt;
  font-weight: 700;
  margin-bottom: 6mm;
}}
.flyleaf-subtitle {{
  font-family: "PingFang SC", "STHeiti", sans-serif;
  font-size: 14pt;
  letter-spacing: 2pt;
  color: #1b4965;
}}
.signoff-table {{
  width: 78%;
  margin: 0 auto;
  border-collapse: collapse;
  font-size: 11.5pt;
}}
.signoff-table td {{
  padding: 7pt 6pt;
  vertical-align: bottom;
}}
.sign-label {{
  width: 44%;
  text-align: right;
  font-weight: 600;
  padding-right: 12pt;
}}
.sign-val {{
  width: 56%;
  border-bottom: 0.8pt solid #333;
  text-align: center;
}}
.flyleaf-footer {{
  text-align: center;
  margin-top: 18mm;
  font-size: 11.5pt;
  line-height: 2.0;
}}

.toc-page {{
  page: toc;
  break-after: page;
}}
.toc-heading {{
  font-family: "PingFang SC", "STHeiti", sans-serif;
  font-size: 16pt;
  font-weight: 700;
  text-align: center;
  margin: 0 0 12mm 0;
  color: #111;
}}
.toc-list {{
  list-style: none;
  padding: 0;
  margin: 0;
}}
.toc-list li {{
  margin: 3.5pt 0;
  line-height: 1.55;
}}
.toc-list a {{
  color: #1a1a1a;
  text-decoration: none;
}}
.toc-l1 {{
  font-family: "PingFang SC", "STHeiti", sans-serif;
  font-weight: 700;
  font-size: 11pt;
  margin-top: 8pt !important;
}}
.toc-l2 {{
  padding-left: 14pt;
  font-size: 10.2pt;
}}
.toc-l3 {{
  padding-left: 28pt;
  font-size: 9.6pt;
  color: #333;
}}

.report-body {{
  counter-reset: page 1;
}}
h1, h2, h3, h4, h5, h6 {{
  font-family: "PingFang SC", "STHeiti", "Heiti SC", "Noto Sans CJK SC", sans-serif;
  color: #111;
  break-after: avoid;
  page-break-after: avoid;
}}
h1 {{
  font-size: 15pt;
  font-weight: 700;
  margin: 14pt 0 8pt 0;
  padding-bottom: 3pt;
  border-bottom: 1pt solid #1b4965;
}}
h1.chapter-h1 {{
  break-before: page;
  page-break-before: always;
  margin-top: 0;
}}
h2 {{
  font-size: 13pt;
  font-weight: 700;
  margin: 12pt 0 6pt 0;
}}
h3 {{
  font-size: 11.5pt;
  font-weight: 600;
  margin: 9pt 0 4pt 0;
}}
h4 {{
  font-size: 10.5pt;
  font-weight: 600;
  margin: 7pt 0 3pt 0;
}}

p.body-p {{
  margin: 0 0 6pt 0;
  text-indent: 2em;
  text-align: justify;
  overflow-wrap: anywhere;
}}
p.caption {{
  margin: 5pt 0 10pt 0;
  text-align: center;
  text-indent: 0;
  font-family: "PingFang SC", "STHeiti", sans-serif;
  font-size: 9.5pt;
  font-weight: 600;
  color: #2c3e50;
  break-after: avoid;
}}

.report-list {{
  margin: 4pt 0 8pt 0;
  padding-left: 24pt;
}}
.report-list li {{
  margin: 2.5pt 0;
  text-align: justify;
}}
.list-l1 {{ margin-left: 16pt; }}
.list-l2 {{ margin-left: 32pt; }}

pre.code-block {{
  background: #f6f8fa;
  border: 0.6pt solid #d0d7de;
  border-radius: 3pt;
  padding: 7pt 9pt;
  font-family: "Menlo", "Courier New", monospace;
  font-size: 8.8pt;
  line-height: 1.45;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  break-inside: avoid;
}}
code {{
  font-family: "Menlo", "Courier New", monospace;
  font-size: 0.92em;
  background: #f3f4f6;
  padding: 0 2pt;
  border-radius: 2pt;
}}

.report-table {{
  width: 100%;
  border-collapse: collapse;
  margin: 6pt 0 10pt 0;
  font-size: 9pt;
  line-height: 1.42;
  table-layout: auto;
}}
.report-table.compact-table {{
  font-size: 8pt;
}}
.report-table thead {{
  display: table-header-group;
}}
.report-table tr {{
  break-inside: avoid;
  page-break-inside: avoid;
}}
.report-table th, .report-table td {{
  border: 0.6pt solid #94a3b8;
  padding: 4pt 5.5pt;
  vertical-align: middle;
  overflow-wrap: anywhere;
}}
.report-table th {{
  background: #e8eef5;
  color: #0f172a;
  font-family: "PingFang SC", "STHeiti", sans-serif;
  font-weight: 600;
  text-align: center;
}}
.report-table td.num-cell {{
  text-align: right;
  font-variant-numeric: tabular-nums;
}}
.report-table tr.summary-row td {{
  background: #f1f5f9;
  font-weight: 700;
}}

.figure-group {{
  margin: 8pt 0 10pt 0;
  break-inside: avoid;
  page-break-inside: avoid;
}}
.media-wrap {{
  text-align: center;
  margin: 6pt 0 3pt 0;
}}
.media-wrap img {{
  max-width: 100%;
  max-height: 185mm;
  height: auto;
  display: inline-block;
}}
.landscape-block {{
  page: landscape_page;
}}
a.xref {{
  color: #1b4965;
  text-decoration: none;
}}
"""
