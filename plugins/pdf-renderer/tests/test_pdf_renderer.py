"""Tests for the production AtomDocs PDF renderer plugin."""

from __future__ import annotations

import io
from pathlib import Path

from pypdf import PdfReader, PdfWriter
import pytest

from atomdocs import PresentationError
from atomdocs_pdf_renderer import compose_pdf
from atomdocs_pdf_renderer.renderer import _split_options


def _blank_pdf(pages: int, *, width: float = 595, height: float = 842) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=width, height=height)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_compose_pdf_watermark_replace_and_append(tmp_path: Path) -> None:
    base = _blank_pdf(3)
    signed = tmp_path / "signed-page2.pdf"
    signed.write_bytes(_blank_pdf(1, width=600, height=850))
    appendix = tmp_path / "approval.pdf"
    appendix.write_bytes(_blank_pdf(2))

    result = compose_pdf(
        base,
        project_root=tmp_path,
        watermark="内部评审草稿",
        watermark_opacity=0.2,
        replace_pages={2: "signed-page2.pdf"},
        append_pdfs=("approval.pdf",),
        metadata={"title": "可研报告", "creator": "AtomDocs"},
    )
    reader = PdfReader(io.BytesIO(result))
    assert len(reader.pages) == 5
    # Replaced page 2 retains replacement dimensions (600x850)
    assert round(float(reader.pages[1].mediabox.width)) == 600
    assert reader.metadata["/Title"] == "可研报告"
    assert reader.metadata["/Author"] == "AtomDocs"


def test_compose_pdf_blocks_path_escape(tmp_path: Path) -> None:
    base = _blank_pdf(1)
    with pytest.raises(PresentationError, match="escapes project root"):
        compose_pdf(base, project_root=tmp_path, append_pdfs=("../outside.pdf",))


def test_pdf_option_validation() -> None:
    pdf_opts, docx_opts = _split_options(
        {
            "engine": "wps",
            "watermark": "内部审阅",
            "update_fields": True,
            "subset_embedded_fonts": True,
        }
    )
    assert pdf_opts["engine"] == "wps"
    assert pdf_opts["watermark"] == "内部审阅"
    assert docx_opts == {"update_fields": True, "subset_embedded_fonts": True}

    with pytest.raises(PresentationError, match="engine must be"):
        _split_options({"engine": "invalid"})


def test_chrome_print_backend_renders_chinese_pdf(tmp_path: Path) -> None:
    from atomdocs import Block, BlockGraph, Content, PresentationProfile, RenderRequest
    from atomdocs.presentation_lowering import lower_content
    from atomdocs.presentation_models import PhysicalStyle, SemanticStyle, StyleBinding
    from atomdocs_pdf_renderer import PdfRenderer, TARGET_FORMAT
    from atomdocs_pdf_renderer.chrome_print import find_chrome_executable

    if find_chrome_executable() is None:
        pytest.skip("Google Chrome not installed")

    doc = Block("document", "document", "document", None, 0)
    blocks = (
        Block("cover-project-name", "cover-project-name", "paragraph", "document", 1, role="cover-title", text="测试可研项目"),
        Block("cover-report-type", "cover-report-type", "paragraph", "document", 2, role="cover-title", text="可行性研究报告"),
        Block("h1", "h1", "heading", "document", 3, text="总论", depth=1),
        Block("p1", "p1", "paragraph", "h1", 4, text="本项目**总投资**为 342.15 万元。"),
    )
    content = Content("tpl", "1", (), (), (), BlockGraph("document", (doc, *blocks)), "sha256:t")
    kinds = ("heading", "paragraph", "code", "unordered_list", "ordered_list", "table", "media")
    sem = tuple(SemanticStyle(id=k, element_types=(k,), intents={}, required_capabilities=()) for k in kinds)
    phys = tuple(PhysicalStyle(semantic_style=k, target_format="pdf", native_id=k, properties={}) for k in kinds)
    binds = tuple(StyleBinding(selector=f"kind:{k}", semantic_style=k) for k in kinds)
    profile = PresentationProfile(
        id="pdf",
        version="1",
        target_format=TARGET_FORMAT,
        renderer="pdf",
        output=tmp_path / "out.pdf",
        fingerprint="sha256:p",
        template=None,
        template_fingerprint=None,
        style_source=tmp_path / "s.yaml",
        style_fingerprint="sha256:s",
        binding_source=tmp_path / "b.yaml",
        binding_fingerprint="sha256:b",
        normalized_style_source=None,
        normalized_style_fingerprint=None,
        native_binding_source=None,
        native_binding_fingerprint=None,
        semantic_styles=sem,
        physical_styles=phys,
        style_bindings=binds,
        native_bindings=(),
        layout={},
        options={"engine": "chrome", "watermark": "内部审阅"},
    )
    req = RenderRequest(
        content=content,
        profile=profile,
        project_root=tmp_path,
        lowered=lower_content(content, profile),
        publication_metadata=(("title", "测试可研项目"),),
    )
    out = PdfRenderer().render(req)
    reader = PdfReader(io.BytesIO(out.payload))
    assert len(reader.pages) >= 2
    import unicodedata

    full_text = unicodedata.normalize(
        "NFKC",
        "\n".join(page.extract_text() or "" for page in reader.pages),
    )
    assert "测试可研项目" in full_text
    assert "342.15" in full_text
