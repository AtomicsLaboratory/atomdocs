from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH
from lxml import etree

from atomdocs_docx_renderer.template_normalization import (
    NS,
    TemplateNormalizationError,
    normalize_docx,
    w,
)
from atomdocs_docx_renderer.regression_rendering import RegressionRender
from atomdocs_docx_renderer.template_engineering import engineer_template


def _fixture_docx(tmp_path: Path) -> bytes:
    path = tmp_path / "source.docx"
    document = Document()
    paragraph = document.add_paragraph(style="Title")
    paragraph.add_run("规范化")
    emphasized = paragraph.add_run("模板")
    emphasized.style = "Emphasis"
    emphasized.bold = True
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "字段"
    table.cell(0, 1).text = "值"
    document.add_paragraph()
    document.save(path)

    with zipfile.ZipFile(path) as archive:
        parts = {
            name: archive.read(name)
            for name in archive.namelist()
            if not name.endswith("/")
        }
    root = etree.fromstring(parts["word/document.xml"])
    first = root.find(".//w:p", NS)
    assert first is not None
    ppr = first.find("./w:pPr", NS)
    assert ppr is not None
    mark = etree.SubElement(ppr, w("rPr"))
    etree.SubElement(mark, w("highlight")).set(w("val"), "green")
    parts["word/document.xml"] = etree.tostring(
        root,
        encoding="UTF-8",
        xml_declaration=True,
        standalone=True,
    )
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in parts.items():
            archive.writestr(name, payload)
    return output.getvalue()


def _part(payload: bytes, name: str) -> bytes:
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        return archive.read(name)


def test_normalizer_registers_every_observed_element_without_mutating_serializer_capsule(
    tmp_path: Path,
) -> None:
    source = _fixture_docx(tmp_path)

    result = normalize_docx(source)

    assert result.docx == source
    assert result.element_count == len(json.loads(result.bindings_yaml)["bindings"])
    assert result.free_style_element_count == 0
    assert result.source_direct_formatting_element_count > 0
    styles = json.loads(result.styles_yaml)
    assert styles["target_format"] == "docx"
    assert all(
        set(style) == {
            "element_types",
            "intents",
            "native_id",
            "properties",
            "required_capabilities",
        }
        for style in styles["registered_styles"].values()
    )


def test_paragraph_mark_formatting_does_not_leak_into_registered_text_run_recipe(
    tmp_path: Path,
) -> None:
    result = normalize_docx(_fixture_docx(tmp_path))
    styles = json.loads(result.styles_yaml)
    bindings = json.loads(result.bindings_yaml)["bindings"]
    paragraph = bindings["paragraph-0001"]["registered_style"]
    run = bindings["run-0001"]["registered_style"]
    paragraph_recipe = styles["registered_styles"][paragraph]["properties"]
    run_recipe = styles["registered_styles"][run]["properties"]
    assert "w:highlight" in paragraph_recipe["ooxml_containers"]["pPr"]
    assert "w:highlight" not in run_recipe["ooxml_containers"]["rPr"]


def test_normalizer_preserves_last_rendered_page_break_marker(tmp_path: Path) -> None:
    source = _fixture_docx(tmp_path)
    with zipfile.ZipFile(io.BytesIO(source)) as archive:
        parts = {
            name: archive.read(name)
            for name in archive.namelist()
            if not name.endswith("/")
        }
    document = etree.fromstring(parts["word/document.xml"])
    run = document.find(".//w:r", NS)
    assert run is not None
    text = run.find("./w:t", NS)
    assert text is not None
    text.addprevious(etree.Element(w("lastRenderedPageBreak")))
    parts["word/document.xml"] = etree.tostring(document)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, payload in parts.items():
            archive.writestr(name, payload)

    result = normalize_docx(output.getvalue())

    normalized = etree.fromstring(_part(result.docx, "word/document.xml"))
    normalized_run = normalized.find(".//w:r", NS)
    assert normalized_run is not None
    assert [etree.QName(child).localname for child in normalized_run] == [
        "lastRenderedPageBreak",
        "t",
    ]


def test_normalizer_preserves_every_non_document_package_part(tmp_path: Path) -> None:
    source = _fixture_docx(tmp_path)
    result = normalize_docx(source)
    with zipfile.ZipFile(io.BytesIO(source)) as left, zipfile.ZipFile(
        io.BytesIO(result.docx)
    ) as right:
        left_parts = {name for name in left.namelist() if not name.endswith("/")}
        right_parts = {name for name in right.namelist() if not name.endswith("/")}
        assert left_parts == right_parts
        for name in left_parts:
            assert left.read(name) == right.read(name)


def test_normalizer_covers_inline_spans_fields_and_header_stories(tmp_path: Path) -> None:
    source = _fixture_docx(tmp_path)
    with zipfile.ZipFile(io.BytesIO(source)) as archive:
        parts = {
            name: archive.read(name)
            for name in archive.namelist()
            if not name.endswith("/")
        }
    document = etree.fromstring(parts["word/document.xml"])
    paragraph = document.find(".//w:p", NS)
    assert paragraph is not None
    hyperlink = etree.SubElement(paragraph, w("hyperlink"))
    hyperlink_run = etree.SubElement(hyperlink, w("r"))
    etree.SubElement(hyperlink_run, w("t")).text = "link"
    field_run = etree.SubElement(paragraph, w("r"))
    etree.SubElement(field_run, w("fldChar")).set(w("fldCharType"), "begin")
    parts["word/document.xml"] = etree.tostring(document)
    parts["word/header1.xml"] = (
        f'<w:hdr xmlns:w="{NS["w"]}"><w:p><w:r><w:t>页眉</w:t></w:r></w:p></w:hdr>'
    ).encode()
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for name, payload in parts.items():
            archive.writestr(name, payload)

    result = normalize_docx(output.getvalue())
    inspection = json.loads(result.inspection_json)

    assert inspection["coverage"]["elements_by_kind"]["inline-span"] == 1
    assert inspection["coverage"]["elements_by_kind"]["field"] == 1
    assert inspection["coverage"]["elements_by_kind"]["header"] == 1
    assert any(
        item["part"] == "word/header1.xml" and item["style_fact_count"] == 3
        for item in inspection["parts"]
    )


def test_story_and_section_roles_separate_physical_variants_without_part_address_ids(
    tmp_path: Path,
) -> None:
    source = tmp_path / "stories.docx"
    document = Document()
    document.add_paragraph("第一节")
    first_header = document.sections[0].header
    first_header.is_linked_to_previous = False
    first_header.paragraphs[0].text = "第一页眉"
    first_header.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.CENTER
    document.add_section(WD_SECTION.NEW_PAGE)
    second_header = document.sections[1].header
    second_header.is_linked_to_previous = False
    second_header.paragraphs[0].text = "第二页眉"
    second_header.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
    document.add_paragraph("第二节")
    document.save(source)

    result = normalize_docx(source.read_bytes())
    styles = json.loads(result.styles_yaml)["registered_styles"]
    domains = {
        item["intents"]["domain"]
        for item in styles.values()
    }

    assert any("section-first/header-default" in domain for domain in domains)
    assert any("section-last/header-default" in domain for domain in domains)
    assert "style/section/document/first" in styles
    assert "style/section/document/last" in styles
    assert all("header1" not in style_id and "header2" not in style_id for style_id in styles)


def test_file_api_publishes_only_an_exact_qualified_template(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.docx"
    source.write_bytes(_fixture_docx(tmp_path))

    class ExactRenderer:
        id = "exact-test"
        priority = 42

        def render(self, source: Path, output: Path, *, dpi: int = 144) -> RegressionRender:
            output.mkdir(parents=True)
            pdf = output / "document.pdf"
            page = output / "page-1.ppm"
            pdf.write_bytes(b"%PDF-test")
            page.write_bytes(b"P6\n1 1\n255\n\x00\x00\x00")
            return RegressionRender(self.id, "test-1", pdf, (page,), dpi)

    monkeypatch.setattr(
        "atomdocs_docx_renderer.template_engineering.select_regression_renderer",
        lambda required: ExactRenderer(),
    )
    output = tmp_path / "engineered"

    result = engineer_template(source, output, renderer_id="exact-test")

    assert result.changed_pixels == 0
    assert result.reference.read_bytes() == source.read_bytes()
    assert set(path.name for path in output.iterdir()) == {
        "bindings.yaml",
        "content.md",
        "inspection.json",
        "qualification.json",
        "reference.docx",
        "styles.yaml",
        "template.docx",
    }
    qualification = json.loads(result.qualification.read_text(encoding="utf-8"))
    assert qualification["exact"] is True
    assert qualification["changed_pixels"] == 0
    assert qualification["renderer"]["id"] == "exact-test"
    assert qualification["renderer"]["stabilization_attempts"] == {
        "candidate": 3,
        "reference": 3,
    }


def test_missing_character_style_uses_paragraph_and_direct_formatting(tmp_path: Path) -> None:
    from atomdocs_docx_renderer.template_normalization import StyleTable, observe
    styles = etree.fromstring(
        f'<w:styles xmlns:w="{NS["w"]}"><w:style w:type="paragraph" w:styleId="Normal" w:default="1">'
        '<w:rPr><w:color w:val="123456"/></w:rPr></w:style></w:styles>'
    )
    root = etree.fromstring(
        f'<w:document xmlns:w="{NS["w"]}"><w:body><w:p><w:pPr><w:rPr>'
        '<w:rStyle w:val="AbsentMark"/><w:i/></w:rPr></w:pPr><w:r><w:rPr>'
        '<w:rStyle w:val="AbsentRun"/><w:b/></w:rPr><w:t>Retained</w:t></w:r></w:p></w:body></w:document>'
    )
    elements = tuple(observe(root, StyleTable(styles), part="word/document.xml", story_role="body"))
    run = next(element for element in elements if element.kind == "run")
    values = {node.tag: node for node in dict(run.containers)["rPr"]}
    assert values[w("color")].get(w("val")) == "123456"
    assert w("b") in values
    assert w("i") not in values  # Paragraph-mark italics do not style text.
    assert w("rStyle") not in values
