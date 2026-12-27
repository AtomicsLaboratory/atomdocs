from __future__ import annotations

import hashlib
import zipfile
from importlib.metadata import distribution
from pathlib import Path

import yaml
from docx import Document
from docx.oxml.ns import qn
from lxml import etree
import pytest

from atomdocs import Block, BuildSelection, build
from atomdocs.errors import PresentationError
from atomdocs_docx_renderer.fonts import resolve_embedded_fonts
from atomdocs_docx_renderer.ooxml import (
    NS,
    R_NS,
    StyleMap,
    _paragraph,
    replace_native_slots,
    resolve_styles,
)


def test_native_slots_preserve_structure_fill_table_and_replace_range() -> None:
    document = etree.fromstring(
        b'<w:document xmlns:w="http://schemas.openxmlformats.org/'
        b'wordprocessingml/2006/main"><w:body>'
        b'<w:p><w:r><w:t>fixed</w:t></w:r></w:p>'
        b'<w:tbl><w:tblPr/><w:tr><w:tc><w:tcPr><w:tcW w:w="100"/></w:tcPr>'
        b'<w:p><w:pPr/><w:r><w:rPr/><w:t>old</w:t></w:r></w:p>'
        b'</w:tc></w:tr></w:tbl>'
        b'<w:p><w:r><w:t>old start</w:t></w:r></w:p>'
        b'<w:p><w:r><w:t>old end</w:t></w:r></w:p>'
        b'<w:sectPr/></w:body></w:document>'
    )
    blocks = (
        Block("fixed", "fixed", "paragraph", None, 0, text="fixed"),
        Block(
            "form",
            "form",
            "table",
            None,
            1,
            rows=(("new value",),),
        ),
        Block("heading", "heading", "heading", None, 2, text="New heading", depth=1),
        Block(
            "steps",
            "steps",
            "ordered_list",
            None,
            3,
            items=("First", "Second"),
        ),
    )
    slots = (
        {"mode": "preserve", "block": "fixed", "target": "p-fixed"},
        {"mode": "table", "block": "form", "target": "table-form"},
        {
            "mode": "range",
            "from_block": "heading",
            "through_block": "steps",
            "target_start": "range-start",
            "target_end": "range-end",
        },
    )
    bindings = {
        "p-fixed": "word/document.xml::/w:document/w:body/w:p[1]",
        "table-form": "word/document.xml::/w:document/w:body/w:tbl[1]",
        "range-start": "word/document.xml::/w:document/w:body/w:p[2]",
        "range-end": "word/document.xml::/w:document/w:body/w:p[3]",
    }
    styles = StyleMap(
        blocks={item.id: "a" for item in blocks},
        fonts={},
        native_styles={"a": "a"},
    )

    result = replace_native_slots(
        etree.tostring(document),
        blocks,
        slots,
        bindings,
        styles,
        physical_properties={"steps": {"literal_marker": "decimal"}},
    )
    root = etree.fromstring(result)

    assert root.xpath("string(.//w:tbl/w:tr/w:tc/w:p/w:r/w:t)", namespaces=NS) == "new value"
    assert len(root.xpath(".//w:tbl/w:tblPr", namespaces=NS)) == 1
    assert len(root.xpath(".//w:tbl/w:tr/w:tc/w:tcPr/w:tcW", namespaces=NS)) == 1
    assert root.xpath(".//w:body/w:p//w:t/text()", namespaces=NS) == [
        "fixed",
        "New heading",
        "1. First",
        "2. Second",
    ]


def test_native_text_slots_update_header_field_and_inline_without_losing_relationships() -> None:
    story = etree.fromstring(
        b'<w:hdr xmlns:w="http://schemas.openxmlformats.org/'
        b'wordprocessingml/2006/main" '
        b'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        b'<w:p><w:fldSimple w:instr=" TITLE "><w:r><w:rPr/><w:t>old title</w:t>'
        b'</w:r></w:fldSimple></w:p>'
        b'<w:p><w:hyperlink r:id="rId9"><w:r><w:t>old link</w:t></w:r>'
        b'</w:hyperlink></w:p></w:hdr>'
    )
    blocks = (
        Block("title", "title", "paragraph", None, 0, text="New title"),
        Block("link", "link", "paragraph", None, 1, text="New link"),
    )
    slots = (
        {"mode": "text", "block": "title", "target": "header-field"},
        {"mode": "text", "block": "link", "target": "header-link"},
    )
    bindings = {
        "header-field": "word/header1.xml::/w:hdr/w:p[1]/w:fldSimple",
        "header-link": "word/header1.xml::/w:hdr/w:p[2]/w:hyperlink",
    }
    styles = StyleMap(
        blocks={item.id: "a" for item in blocks},
        fonts={},
        native_styles={"a": "a"},
    )

    result = replace_native_slots(
        etree.tostring(story),
        blocks,
        slots,
        bindings,
        styles,
        part="word/header1.xml",
    )
    root = etree.fromstring(result)

    assert root.xpath(".//w:fldSimple/@w:instr", namespaces=NS) == [" TITLE "]
    assert root.xpath(".//w:fldSimple//w:t/text()", namespaces=NS) == ["New title"]
    assert root.xpath(
        ".//w:hyperlink/@r:id", namespaces={**NS, "r": R_NS}
    ) == ["rId9"]
    assert root.xpath(".//w:hyperlink//w:t/text()", namespaces=NS) == ["New link"]


def test_paragraph_preserves_explicit_line_breaks() -> None:
    paragraph = _paragraph("第一行\n第二行", "Normal")

    assert paragraph.xpath(".//w:t/text()", namespaces=NS) == ["第一行", "第二行"]
    assert len(paragraph.xpath(".//w:br", namespaces=NS)) == 1


def _make_template(path: Path) -> None:
    document = Document()
    for style_name in (
        "Normal",
        "Heading 1",
        "Heading 2",
        "Heading 3",
        "Heading 4",
        "Heading 5",
        "Heading 6",
        "List Bullet",
        "List Number",
        "Title",
        "Subtitle",
    ):
        style = document.styles[style_name]
        style.font.name = "PingFang SC"
        style.element.get_or_add_rPr().get_or_add_rFonts().set(
            qn("w:eastAsia"), "PingFang SC"
        )
    document.add_heading("保留的模板封面", 0)
    document.sections[0].header.paragraphs[0].text = "AtomDocs Renderer"
    document.add_paragraph("Native replacement boundary")
    document.save(path)


def _write_project(
    root: Path,
    *,
    include_media: bool = False,
    embed_fonts: bool = False,
) -> None:
    (root / "data").mkdir()
    (root / "templates").mkdir()
    (root / "presentation").mkdir()
    _make_template(root / "reference.docx")
    (root / "domain.py").write_text(
        """from pathlib import Path
from pydantic import BaseModel, Field
from atomdocs import DomainPlugin

class Project(BaseModel):
    name: str = Field(min_length=1)
    budget: float = Field(gt=0)

ROOT = Path(__file__).parent
plugin = DomainPlugin(id="docx-test", models={"project": Project}, template_dirs=(ROOT / "templates",))
""",
        encoding="utf-8",
    )
    (root / "data" / "project.yaml").write_text(
        "name: 本地文档工程\nbudget: 330.00\n",
        encoding="utf-8",
    )
    template_source = """<!-- atomdocs: id=title role=document-title -->
# [[project.name]]

<!-- atomdocs: id=budget role=budget -->
项目预算为 [[project.budget]] 万元。

<!-- atomdocs: id=layers -->
- 数据：YAML
- 内容：Template Source
- 表现：DOCX Renderer

<!-- atomdocs: id=assets -->
| 层次 | 资产 |
|---|---|
| Data | Record |
| Content | Block IR |
| Presentation | Renderer |
"""
    if include_media:
        (root / "assets").mkdir()
        (root / "assets" / "architecture.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="80" height="40">'
            '<rect width="80" height="40" fill="#336699"/></svg>',
            encoding="utf-8",
        )
        template_source += """
<!-- atomdocs: id=architecture role=architecture-diagram -->
![系统架构](assets/architecture.svg)
"""
    (root / "templates" / "report.md").write_text(
        template_source,
        encoding="utf-8",
    )
    manifest = {
        "schema_version": "2",
        "domain": "./domain.py:plugin",
        "records": {"project": "data/project.yaml"},
        "content": {"template": "report.md"},
        "presentations": {
            "markdown": {
                "target_format": "markdown",
                "renderer": "markdown",
                "output": "output/report.md",
                "style_architecture": "markdown",
            },
            "docx": {
                "target_format": "docx",
                "renderer": "docx",
                "output": "output/report.docx",
                "style_architecture": "docx",
                "layout": {
                    "native_slots": [
                        {
                            "mode": "range",
                            "from_block": "title",
                            "through_block": (
                                "architecture" if include_media else "assets"
                            ),
                            "target_start": "native-content-boundary",
                            "target_end": "native-content-boundary",
                        }
                    ]
                },
            },
        },
        "style_architectures": {
            "markdown": {
                "target_format": "markdown",
                "registered_styles": "presentation/markdown.styles.yaml",
                "bindings": "presentation/markdown.bindings.yaml",
            },
            "docx": {
                "target_format": "docx",
                "registered_styles": "presentation/docx.styles.yaml",
                "bindings": "presentation/docx.bindings.yaml",
                "template": "reference.docx",
                "native_bindings": "presentation/docx.native.bindings.yaml",
            },
        },
    }
    bindings = {
        "schema_version": "1",
        "bindings": {
            "role:document-title": "document-title",
            "depth:1": "heading-1",
            "depth:2": "heading-2",
            "depth:3": "heading-3",
            "depth:4": "heading-4",
            "depth:5": "heading-5",
            "depth:6": "heading-6",
            "kind:paragraph": "body",
            "kind:code": "code",
            "kind:unordered_list": "unordered-list",
            "kind:ordered_list": "ordered-list",
            "kind:table": "table",
            "kind:media": "media",
        },
    }
    markdown_styles = {
        "document-title": (["heading"], "atx"),
        **{f"heading-{level}": (["heading"], "atx") for level in range(1, 7)},
        "body": (["paragraph"], "plain"),
        "code": (["code"], "fenced"),
        "unordered-list": (["unordered_list"], "dash-list"),
        "ordered-list": (["ordered_list"], "decimal-list"),
        "table": (["table"], "pipe-table"),
        "media": (["media"], "image"),
    }
    docx_styles = {
        "document-title": (["heading"], "Title"),
        **{
            f"heading-{level}": (["heading"], f"Heading {level}")
            for level in range(1, 7)
        },
        "body": (["paragraph"], "Normal"),
        "code": (["code"], "Normal"),
        "unordered-list": (["unordered_list"], "List Bullet"),
        "ordered-list": (["ordered_list"], "List Number"),
        "table": (["table"], "Table Grid"),
        "media": (["media"], "Normal"),
    }
    for target_format, styles in (
        ("markdown", markdown_styles),
        ("docx", docx_styles),
    ):
        (root / "presentation" / f"{target_format}.styles.yaml").write_text(
            yaml.safe_dump(
                {
                    "schema_version": "1",
                    "target_format": target_format,
                    "registered_styles": {
                        style_id: {
                            "element_types": element_types,
                            "native_id": native_id,
                            **(
                                {"properties": {"cell_paragraph_style": "Normal"}}
                                if target_format == "docx" and style_id == "table"
                                else {}
                            ),
                        }
                        for style_id, (element_types, native_id) in styles.items()
                    },
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
    for target_format in ("markdown", "docx"):
        (root / "presentation" / f"{target_format}.bindings.yaml").write_text(
            yaml.safe_dump(bindings, sort_keys=False),
            encoding="utf-8",
        )
    (root / "presentation" / "docx.native.bindings.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": "1",
                "kind": "element-style-bindings",
                "bindings": {
                    "native-content-boundary": {
                        "kind": "paragraph",
                        "target": "word/document.xml::/w:document/w:body/w:p[2]",
                        "registered_style": "body",
                    }
                },
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    if embed_fonts:
        manifest["presentations"]["docx"]["options"] = {
            "east_asia_font": "Noto Sans CJK SC",
            "embedded_fonts": [
                {
                    "family": "Noto Sans CJK SC",
                    "style": "regular",
                    "source": "builtin:noto-sans-cjk-sc-regular",
                },
                {
                    "family": "Noto Sans CJK SC",
                    "style": "bold",
                    "source": "builtin:noto-sans-cjk-sc-bold",
                },
            ],
            "required_fonts": ["Noto Sans CJK SC"],
        }
    (root / "atomdocs.yaml").write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _registered_styles(root: Path, target_format: str) -> tuple[Path, dict]:
    path = root / "presentation" / f"{target_format}.styles.yaml"
    return path, yaml.safe_load(path.read_text(encoding="utf-8"))


def _write_registered_styles(path: Path, document: dict) -> None:
    path.write_text(
        yaml.safe_dump(document, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _set_native_range(root: Path, first: str, last: str) -> None:
    path = root / "atomdocs.yaml"
    manifest = yaml.safe_load(path.read_text(encoding="utf-8"))
    slot = manifest["presentations"]["docx"]["layout"]["native_slots"][0]
    slot["from_block"] = first
    slot["through_block"] = last
    path.write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _style_bindings(root: Path) -> tuple[Path, dict]:
    path = root / "presentation" / "docx.bindings.yaml"
    return path, yaml.safe_load(path.read_text(encoding="utf-8"))


def _part_hashes(path: Path) -> dict[str, str]:
    with zipfile.ZipFile(path) as package:
        return {
            name: hashlib.sha256(package.read(name)).hexdigest()
            for name in package.namelist()
        }


def test_installed_renderer_builds_docx_and_preserves_template_parts(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_project(project)

    result = build(project)

    markdown = result.artifacts["markdown"]
    docx = result.artifacts["docx"]
    output = docx.path
    assert markdown.path.read_text(encoding="utf-8").startswith("# 本地文档工程")
    assert markdown.content_fingerprint == docx.content_fingerprint
    assert docx.presentation_template_fingerprint is not None
    document = Document(output)
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    table_text = "\n".join(
        cell.text
        for table in document.tables
        for row in table.rows
        for cell in row.cells
    )
    assert "保留的模板封面" in text
    assert "本地文档工程" in text
    assert "项目预算为 330.0 万元" in text
    assert "Native replacement boundary" not in text
    assert "Presentation" in table_text
    assert document.sections[0].header.paragraphs[0].text == "AtomDocs Renderer"

    before = _part_hashes(project / "reference.docx")
    after = _part_hashes(output)
    assert before.keys() == after.keys()
    assert {name for name in before if before[name] != after[name]} == {
        "word/document.xml"
    }


def test_docx_renderer_embeds_portable_east_asian_font_faces(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_project(project, embed_fonts=True)

    result = build(project)

    assert (
        result.artifacts["markdown"].content_fingerprint
        == result.artifacts["docx"].content_fingerprint
    )
    with zipfile.ZipFile(result.artifacts["docx"].path) as package:
        names = set(package.namelist())
        font_parts = sorted(
            name for name in names if name.startswith("word/fonts/atomdocs-")
        )
        assert len(font_parts) == 2
        assert all(
            package.getinfo(name).date_time == (1980, 1, 1, 0, 0, 0)
            and package.getinfo(name).compress_type == zipfile.ZIP_DEFLATED
            for name in font_parts
        )
        assert all(not package.read(name).startswith(b"OTTO") for name in font_parts)
        font_table = etree.fromstring(package.read("word/fontTable.xml"))
        relationships = package.read(
            "word/_rels/fontTable.xml.rels"
        ).decode("utf-8")
        content_types = package.read("[Content_Types].xml").decode("utf-8")
        styles = etree.fromstring(package.read("word/styles.xml"))

    embedded = font_table.xpath(
        './w:font[@w:name="Noto Sans CJK SC"]/*['
        "self::w:embedRegular or self::w:embedBold]",
        namespaces=NS,
    )
    assert len(embedded) == 2
    assert all(node.get(qn("w:fontKey")) for node in embedded)
    assert all(node.get(qn("r:id")) in relationships for node in embedded)
    assert "application/vnd.openxmlformats-officedocument.obfuscatedFont" in (
        content_types
    )
    assert styles.xpath(
        './/w:rFonts[@w:eastAsia="Noto Sans CJK SC"]',
        namespaces=NS,
    )
    assert not styles.xpath('.//w:rFonts[@w:eastAsiaTheme]', namespaces=NS)


def test_docx_renderer_rejects_font_license_that_forbids_embedding(
    tmp_path: Path,
) -> None:
    source = Path(
        distribution("mpl-font").locate_file(
            "mpl_font/fonts/noto/NotoSansCJKsc-Regular.otf"
        )
    )
    payload = bytearray(source.read_bytes())
    table_count = int.from_bytes(payload[4:6], "big")
    os2_offset = next(
        int.from_bytes(payload[offset + 8 : offset + 12], "big")
        for offset in range(12, 12 + table_count * 16, 16)
        if payload[offset : offset + 4] == b"OS/2"
    )
    payload[os2_offset + 8 : os2_offset + 10] = (0x0002).to_bytes(2, "big")
    restricted = tmp_path / "restricted.otf"
    restricted.write_bytes(payload)

    with pytest.raises(PresentationError, match="QG-PRESENTATION-FONT-LICENSE"):
        resolve_embedded_fonts(
            [
                {
                    "family": "Noto Sans CJK SC",
                    "style": "regular",
                    "source": "restricted.otf",
                }
            ],
            tmp_path,
        )


def test_docx_renderer_writes_publication_metadata_to_core_properties(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_project(project)

    result = build(
        project,
        selection=BuildSelection(
            publication_metadata=(
                ("creator", "宋涤非"),
                ("last_modified_by", "宋涤非"),
            )
        ),
    )

    artifact = result.artifacts["docx"]
    document = Document(artifact.path)
    assert document.core_properties.author == "宋涤非"
    assert document.core_properties.last_modified_by == "宋涤非"
    assert dict(artifact.publication_metadata) == {
        "creator": "宋涤非",
        "last_modified_by": "宋涤非",
    }


def test_docx_renderer_writes_code_block_as_monospace_paragraphs(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_project(project)
    template = project / "templates" / "report.md"
    template.write_text(
        template.read_text(encoding="utf-8")
        + '\n<!-- atomdocs: id=code -->\n```yaml\nid: "budget:approved"\nvalue: 335\n```\n',
        encoding="utf-8",
    )
    _set_native_range(project, "title", "code")

    result = build(project)
    document = Document(result.artifacts["docx"].path)
    code = [paragraph for paragraph in document.paragraphs if "budget:approved" in paragraph.text]

    assert len(code) == 1
    assert code[0].runs[0].font.name == "Courier New"


def test_table_geometry_is_explicit_and_header_repeats(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_project(project)
    output = build(project).artifacts["docx"].path

    with zipfile.ZipFile(output) as package:
        payload = package.read("word/document.xml").decode("utf-8")

    assert "<w:tblW" in payload and 'w:type="dxa"' in payload
    assert "<w:tblGrid>" in payload
    assert "<w:tcMar>" in payload
    assert "<w:tblHeader" in payload
    assert payload.count("<w:cantSplit") == 4


def test_media_resource_is_linked_in_markdown_and_embedded_in_docx(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_project(project, include_media=True)

    result = build(project)

    markdown = result.artifacts["markdown"].path.read_text(encoding="utf-8")
    assert "![系统架构](../assets/architecture.svg)" in markdown
    docx_path = result.artifacts["docx"].path
    assert len(Document(docx_path).inline_shapes) == 1
    with zipfile.ZipFile(docx_path) as package:
        media_parts = [
            name for name in package.namelist() if name.startswith("word/media/atomdocs-")
        ]
        assert len(media_parts) == 1
        relationships = package.read("word/_rels/document.xml.rels").decode("utf-8")
        content_types = package.read("[Content_Types].xml").decode("utf-8")
        document = package.read("word/document.xml").decode("utf-8")
    assert media_parts[0].removeprefix("word/") in relationships
    assert "image/svg+xml" in content_types
    assert "architecture-diagram" not in document
    assert "系统架构" in document
    assert ":embed=" in document


def test_invalid_native_target_writes_no_artifacts_from_the_build(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_project(project)
    bindings_path = project / "presentation" / "docx.native.bindings.yaml"
    bindings = yaml.safe_load(bindings_path.read_text(encoding="utf-8"))
    bindings["bindings"]["native-content-boundary"]["target"] = (
        "word/document.xml::/w:document/w:body/w:p[99]"
    )
    bindings_path.write_text(
        yaml.safe_dump(bindings, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    with pytest.raises(PresentationError, match="QG-PRESENTATION-RENDER"):
        build(project)

    assert not (project / "output" / "report.md").exists()
    assert not (project / "output" / "report.docx").exists()


def test_docx_styles_are_resolved_only_from_lowered_registered_bindings(
    tmp_path: Path,
) -> None:
    template = tmp_path / "reference.docx"
    _make_template(template)
    with zipfile.ZipFile(template) as package:
        root = etree.fromstring(package.read("word/styles.xml"))

    for style_id in ("Heading6", "ListNumber", "TableGrid"):
        matches = root.xpath(f'./w:style[@w:styleId="{style_id}"]', namespaces=NS)
        if matches:
            root.remove(matches[0])

    block = Block(
        id="body",
        definition_id="body",
        kind="paragraph",
        parent_id="document",
        order=1,
        text="Only a paragraph.",
    )
    styles = resolve_styles(etree.tostring(root), (block,), {"body": "Normal"})

    assert styles.style_for(block) == "Normal"
    with pytest.raises(PresentationError, match="no registered native style"):
        resolve_styles(etree.tostring(root), (block,), {"body": "Table Grid"})


def test_style_bindings_target_block_and_slot_objects(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_project(project)
    bindings_path, bindings = _style_bindings(project)
    bindings["bindings"].update(
        {"block:title": "document-title", "slot:project": "subtitle"}
    )
    bindings_path.write_text(yaml.safe_dump(bindings, sort_keys=False), encoding="utf-8")
    styles_path, styles = _registered_styles(project, "docx")
    styles["registered_styles"]["subtitle"] = {
        "element_types": ["paragraph"],
        "native_id": "Subtitle",
    }
    _write_registered_styles(styles_path, styles)

    output = build(project).artifacts["docx"].path

    with zipfile.ZipFile(output) as package:
        root = etree.fromstring(package.read("word/document.xml"))
    paragraphs = {
        "".join(node.xpath(".//w:t/text()", namespaces=NS)): node
        for node in root.xpath(".//w:body/w:p", namespaces=NS)
    }
    title_style = paragraphs["本地文档工程"].xpath(
        "./w:pPr/w:pStyle/@w:val", namespaces=NS
    )
    budget_style = paragraphs["项目预算为 330.0 万元。"].xpath(
        "./w:pPr/w:pStyle/@w:val", namespaces=NS
    )
    assert title_style == ["Title"]
    assert budget_style == ["Subtitle"]


def test_physical_paragraph_properties_are_lowered_to_ooxml(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_project(project)
    styles_path, styles = _registered_styles(project, "docx")
    styles["registered_styles"]["body"] = {
        "element_types": ["paragraph"],
        "native_id": "Normal",
        "properties": {
                "paragraph": {
                    "alignment": "both",
                    "keep_next": True,
                    "keep_lines": False,
                    "widow_control": False,
                    "spacing": {
                        "before": 0,
                        "after": 0,
                        "line": 360,
                        "line_rule": "auto",
                    },
                    "indentation": {
                        "first_line": 480,
                        "first_line_chars": 200,
                    },
                }
        },
    }
    _write_registered_styles(styles_path, styles)

    output = build(project).artifacts["docx"].path

    with zipfile.ZipFile(output) as package:
        root = etree.fromstring(package.read("word/document.xml"))
    paragraph = root.xpath(
        ".//w:body/w:p[.//w:t[contains(., '项目预算')]]",
        namespaces=NS,
    )[0]
    assert paragraph.xpath("./w:pPr/w:keepNext", namespaces=NS)
    assert paragraph.xpath(
        "./w:pPr/w:keepLines/@w:val", namespaces=NS
    ) == ["0"]
    assert paragraph.xpath(
        "./w:pPr/w:widowControl/@w:val", namespaces=NS
    ) == ["0"]
    assert paragraph.xpath(
        "./w:pPr/w:spacing/@w:line", namespaces=NS
    ) == ["360"]
    assert paragraph.xpath(
        "./w:pPr/w:ind/@w:firstLine", namespaces=NS
    ) == ["480"]
    assert paragraph.xpath(
        "./w:pPr/w:ind/@w:firstLineChars", namespaces=NS
    ) == ["200"]
    assert paragraph.xpath("./w:pPr/w:jc/@w:val", namespaces=NS) == ["both"]


def test_physical_image_properties_control_size_and_flow(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_project(project, include_media=True)
    styles_path, styles = _registered_styles(project, "docx")
    styles["registered_styles"]["media"] = {
        "element_types": ["media"],
        "native_id": "Normal",
        "properties": {
                "paragraph": {
                    "alignment": "center",
                    "keep_next": True,
                    "indentation": {
                        "first_line": 0,
                        "first_line_chars": 0,
                    },
                },
                "image": {
                    "width_inches": 5.5,
                    "height_inches": 2.75,
                },
        },
    }
    _write_registered_styles(styles_path, styles)

    output = build(project).artifacts["docx"].path

    with zipfile.ZipFile(output) as package:
        root = etree.fromstring(package.read("word/document.xml"))
    paragraph = root.xpath(".//w:body/w:p[.//w:drawing]", namespaces=NS)[0]
    assert paragraph.xpath("./w:pPr/w:keepNext", namespaces=NS)
    assert paragraph.xpath("./w:pPr/w:jc/@w:val", namespaces=NS) == ["center"]
    assert paragraph.xpath(
        ".//*[local-name()='extent']/@cx",
        namespaces=NS,
    ) == [str(round(5.5 * 914400))]
    assert paragraph.xpath(
        ".//*[local-name()='extent']/@cy",
        namespaces=NS,
    ) == [str(round(2.75 * 914400))]
    assert paragraph.xpath(
        ".//*[local-name()='ext']/@cx",
        namespaces=NS,
    ) == [str(round(5.5 * 914400))]
    assert paragraph.xpath(
        ".//*[local-name()='ext']/@cy",
        namespaces=NS,
    ) == [str(round(2.75 * 914400))]


def test_required_font_must_be_declared_by_presentation_template(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_project(project)
    manifest_path = project / "atomdocs.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["presentations"]["docx"]["options"] = {
        "required_fonts": ["Noto Sans CJK SC"],
    }
    manifest_path.write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    with pytest.raises(PresentationError, match="QG-PRESENTATION-FONT"):
        build(project)

    assert not (project / "output" / "report.docx").exists()


def test_physical_table_properties_control_repeated_headers_widths_and_merges(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_project(project)
    (project / "templates" / "report.md").write_text(
        """<!-- atomdocs: id=title role=document-title -->
# 精细表头

<!-- atomdocs: id=matrix -->
| 类别 | 工作量 | 费用 | 备注 |
|---|---|---|---|
| 类别 | 人天 | 万元 | 备注 |
| 开发 | 10 | 1.0 | 已确认 |
""",
        encoding="utf-8",
    )
    styles_path, styles = _registered_styles(project, "docx")
    styles["registered_styles"]["table"] = {
        "element_types": ["table"],
        "native_id": "Table Grid",
        "properties": {
                "cell_paragraph_style": "Normal",
                "header_rows": 2,
                "column_widths": [3, 2, 2, 3],
                "column_alignments": ["left", "right", "right", "center"],
                "header_fill": "D9EAF7",
                "table_indent": 0,
                "cell_margins": {
                    "top": 60,
                    "left": 100,
                    "bottom": 60,
                    "right": 100,
                },
                "merges": [
                    {"row": 0, "column": 0, "row_span": 2},
                    {"row": 0, "column": 1, "column_span": 2},
                    {"row": 0, "column": 3, "row_span": 2},
                ],
        },
    }
    _write_registered_styles(styles_path, styles)
    _set_native_range(project, "title", "matrix")

    output = build(project).artifacts["docx"].path

    with zipfile.ZipFile(output) as package:
        root = etree.fromstring(package.read("word/document.xml"))
    table = root.xpath(".//w:body/w:tbl", namespaces=NS)[0]
    assert len(table.xpath("./w:tr/w:trPr/w:tblHeader", namespaces=NS)) == 2
    assert table.xpath(
        "./w:tblPr/w:tblInd/@w:w", namespaces=NS
    ) == ["0"]
    assert table.xpath(
        "./w:tr[1]/w:tc[2]/w:tcPr/w:gridSpan/@w:val", namespaces=NS
    ) == ["2"]
    assert len(table.xpath(".//w:vMerge", namespaces=NS)) == 4
    assert table.xpath(
        "./w:tr[1]/w:tc/w:p/w:pPr/w:jc/@w:val", namespaces=NS
    ) == ["center", "center", "center"]
    assert table.xpath(
        "./w:tr[3]/w:tc/w:p/w:pPr/w:jc/@w:val", namespaces=NS
    ) == ["left", "right", "right", "center"]
    assert table.xpath(
        "./w:tr[1]/w:tc/w:tcPr/w:shd/@w:fill", namespaces=NS
    ) == ["D9EAF7", "D9EAF7", "D9EAF7"]
    assert table.xpath(
        "./w:tblGrid/w:gridCol/@w:w", namespaces=NS
    ) == ["2520", "1680", "1680", "2520"]


def test_each_list_block_gets_a_restarted_real_numbering_instance(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_project(project)
    (project / "templates" / "report.md").write_text(
        """<!-- atomdocs: id=title role=document-title -->
# 列表实例

<!-- atomdocs: id=first -->
1. 第一组甲
2. 第一组乙

<!-- atomdocs: id=second -->
1. 第二组甲
2. 第二组乙
""",
        encoding="utf-8",
    )
    styles_path, styles = _registered_styles(project, "docx")
    styles["registered_styles"]["ordered-list"] = {
        "element_types": ["ordered_list"],
        "native_id": "Normal",
        "properties": {
                "numbering": {
                    "source_style": "List Number",
                    "restart": "block",
                }
        },
    }
    _write_registered_styles(styles_path, styles)
    _set_native_range(project, "title", "second")

    output = build(project).artifacts["docx"].path

    with zipfile.ZipFile(output) as package:
        document = etree.fromstring(package.read("word/document.xml"))
        numbering = etree.fromstring(package.read("word/numbering.xml"))
    paragraphs = {
        "".join(node.xpath(".//w:t/text()", namespaces=NS)): node
        for node in document.xpath(".//w:body/w:p", namespaces=NS)
    }
    first_num = paragraphs["第一组甲"].xpath(
        "./w:pPr/w:numPr/w:numId/@w:val", namespaces=NS
    )
    second_num = paragraphs["第二组甲"].xpath(
        "./w:pPr/w:numPr/w:numId/@w:val", namespaces=NS
    )
    assert len(first_num) == len(second_num) == 1
    assert first_num != second_num
    for num_id in (first_num[0], second_num[0]):
        assert numbering.xpath(
            f'./w:num[@w:numId="{num_id}"]'
            "/w:lvlOverride/w:startOverride[@w:val='1']",
            namespaces=NS,
        )
    assert paragraphs["第一组甲"].xpath(
        "./w:pPr/w:pStyle/@w:val", namespaces=NS
    ) == ["Normal"]
    assert not paragraphs["第一组甲"].xpath(
        "./w:r/w:rPr/w:rFonts", namespaces=NS
    )


def test_profile_can_require_field_updates_on_open(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_project(project)
    manifest_path = project / "atomdocs.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["presentations"]["docx"]["options"] = {"update_fields": True}
    manifest_path.write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    output = build(project).artifacts["docx"].path

    with zipfile.ZipFile(output) as package:
        settings = etree.fromstring(package.read("word/settings.xml"))
    assert settings.xpath(
        "./w:updateFields/@w:val", namespaces=NS
    ) == ["true"]


def test_index_refresh_requires_the_selected_runtime(tmp_path: Path, monkeypatch) -> None:
    project = tmp_path / "project"
    project.mkdir()
    _write_project(project)
    manifest_path = project / "atomdocs.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["presentations"]["docx"]["options"] = {"refresh_indexes": True}
    manifest_path.write_text(yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding="utf-8")
    monkeypatch.delenv("ATOMDOCS_SOFFICE", raising=False)
    with pytest.raises(PresentationError, match="ATOMDOCS_SOFFICE"):
        build(project)
