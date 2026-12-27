"""Deterministic project scaffolding for AtomDocs CLI and MCP."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

from atomdocs import AtomDocsError, PresentationError, load_renderer, load_target_format

SUPPORTED_TEMPLATES = ("minimal",)
_PACKAGE_TIMESTAMP = (2020, 1, 1, 0, 0, 0)


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _write_minimal_docx_template(path: Path) -> None:
    """Create a deterministic, self-contained OOXML template.docx with standard styles and content-anchor."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        '<Override PartName="/word/fontTable.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.fontTable+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/>'
        '<Relationship Id="rId2" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/fontTable" '
        'Target="fontTable.xml"/>'
        "</Relationships>"
    )
    font_table_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:fonts xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:font w:name="Noto Sans CJK SC"/>'
        "</w:fonts>"
    )
    document_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        '<w:p><w:pPr><w:pStyle w:val="Normal"/></w:pPr>'
        "<w:r><w:t>CONTENT_ANCHOR</w:t></w:r></w:p>"
        "<w:sectPr>"
        '<w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440"/>'
        "</w:sectPr>"
        "</w:body>"
        "</w:document>"
    )
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal">'
        '<w:name w:val="Normal"/>'
        '<w:rPr><w:rFonts w:ascii="Noto Sans CJK SC" w:hAnsi="Noto Sans CJK SC" '
        'w:eastAsia="Noto Sans CJK SC" w:cs="Noto Sans CJK SC"/><w:sz w:val="21"/></w:rPr>'
        "</w:style>"
        '<w:style w:type="paragraph" w:styleId="Title">'
        '<w:name w:val="Title"/><w:basedOn w:val="Normal"/>'
        '<w:rPr><w:b/><w:color w:val="1F4D78"/><w:sz w:val="36"/></w:rPr>'
        "</w:style>"
        '<w:style w:type="paragraph" w:styleId="Heading1">'
        '<w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>'
        '<w:rPr><w:b/><w:color w:val="1F4D78"/><w:sz w:val="28"/></w:rPr>'
        "</w:style>"
        '<w:style w:type="paragraph" w:styleId="Heading2">'
        '<w:name w:val="heading 2"/><w:basedOn w:val="Normal"/>'
        '<w:rPr><w:b/><w:color w:val="2E74B5"/><w:sz w:val="24"/></w:rPr>'
        "</w:style>"
        '<w:style w:type="paragraph" w:styleId="Heading3">'
        '<w:name w:val="heading 3"/><w:basedOn w:val="Normal"/>'
        '<w:rPr><w:b/><w:sz w:val="22"/></w:rPr>'
        "</w:style>"
        '<w:style w:type="paragraph" w:styleId="ListBullet">'
        '<w:name w:val="List Bullet"/><w:basedOn w:val="Normal"/>'
        "</w:style>"
        '<w:style w:type="paragraph" w:styleId="ListNumber">'
        '<w:name w:val="List Number"/><w:basedOn w:val="Normal"/>'
        "</w:style>"
        '<w:style w:type="table" w:styleId="TableGrid">'
        '<w:name w:val="Table Grid"/>'
        '<w:tblPr><w:tblBorders>'
        '<w:top w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:left w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:right w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        "</w:tblBorders></w:tblPr>"
        "</w:style>"
        "</w:styles>"
    )
    parts = [
        ("[Content_Types].xml", content_types.encode("utf-8")),
        ("_rels/.rels", root_rels.encode("utf-8")),
        ("word/_rels/document.xml.rels", doc_rels.encode("utf-8")),
        ("word/document.xml", document_xml.encode("utf-8")),
        ("word/styles.xml", styles_xml.encode("utf-8")),
        ("word/fontTable.xml", font_table_xml.encode("utf-8")),
    ]
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in parts:
            info = zipfile.ZipInfo(name, _PACKAGE_TIMESTAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data)


_MARKDOWN_STYLES_YAML = """\
schema_version: "1"
target_format: markdown
registered_styles:
  document-title:
    element_types: [heading]
    intents: {structure: heading, level: 1, role: document-title}
    native_id: atx
    properties: {marker: "#"}
  body:
    element_types: [paragraph]
    intents: {structure: body}
    native_id: plain
  heading-1:
    element_types: [heading]
    intents: {structure: heading, level: 1}
    native_id: atx
  heading-2:
    element_types: [heading]
    intents: {structure: heading, level: 2}
    native_id: atx
  heading-3:
    element_types: [heading]
    intents: {structure: heading, level: 3}
    native_id: atx
  code:
    element_types: [code]
    intents: {structure: code}
    native_id: fenced
  unordered-list:
    element_types: [unordered_list]
    intents: {structure: list, ordered: false}
    native_id: dash-list
  ordered-list:
    element_types: [ordered_list]
    intents: {structure: list, ordered: true}
    native_id: decimal-list
  table:
    element_types: [table]
    intents: {structure: table}
    native_id: pipe-table
  kpi-table:
    element_types: [table]
    intents: {structure: table, role: kpi}
    native_id: pipe-table
  bom-table:
    element_types: [table]
    intents: {structure: table, role: bom}
    native_id: pipe-table
  media:
    element_types: [media]
    intents: {structure: figure}
    native_id: image
"""

_COMMON_BINDINGS_YAML = """\
schema_version: "1"
bindings:
  role:document-title: document-title
  depth:1: heading-1
  depth:2: heading-2
  depth:3: heading-3
  kind:paragraph: body
  kind:code: code
  kind:unordered_list: unordered-list
  kind:ordered_list: ordered-list
  kind:table: table
  role:kpi-table: kpi-table
  role:bom-table: bom-table
  kind:media: media
"""

_DOCX_STYLES_YAML = """\
schema_version: "1"
target_format: docx
registered_styles:
  document-title: {element_types: [heading], intents: {structure: heading, role: document-title}, native_id: Title}
  heading-1: {element_types: [heading], intents: {structure: heading, level: 1}, native_id: Heading 1}
  heading-2: {element_types: [heading], intents: {structure: heading, level: 2}, native_id: Heading 2}
  heading-3: {element_types: [heading], intents: {structure: heading, level: 3}, native_id: Heading 3}
  body: {element_types: [paragraph], intents: {structure: body}, native_id: Normal}
  code: {element_types: [code], intents: {structure: code}, native_id: Normal}
  unordered-list: {element_types: [unordered_list], intents: {structure: list, ordered: false}, native_id: List Bullet}
  ordered-list: {element_types: [ordered_list], intents: {structure: list, ordered: true}, native_id: List Number}
  table:
    element_types: [table]
    intents: {structure: table}
    native_id: Table Grid
    properties:
      cell_paragraph_style: Normal
      table_indent: 120
      cell_margins: {top: 80, left: 100, bottom: 80, right: 100}
      header_fill: E8EEF5
      font_size: 9.0
  kpi-table:
    element_types: [table]
    intents: {structure: table, role: kpi}
    native_id: Table Grid
    properties:
      cell_paragraph_style: Normal
      column_widths: [2400, 3800, 2600]
      column_alignments: [left, left, left]
      table_indent: 120
      cell_margins: {top: 80, left: 100, bottom: 80, right: 100}
      header_fill: E8EEF5
      font_size: 9.0
  bom-table:
    element_types: [table]
    intents: {structure: table, role: bom}
    native_id: Table Grid
    properties:
      cell_paragraph_style: Normal
      column_widths: [1100, 2200, 2100, 950, 1250, 1200]
      column_alignments: [left, left, left, right, center, right]
      table_indent: 120
      cell_margins: {top: 70, left: 80, bottom: 70, right: 80}
      header_fill: E8EEF5
      font_size: 8.5
  media: {element_types: [media], intents: {structure: figure}, native_id: Normal}
"""

_DOCX_BINDINGS_YAML = """\
schema_version: "1"
kind: element-style-bindings
bindings:
  content-anchor:
    kind: paragraph
    target: "word/document.xml::/w:document/w:body/w:p[1]"
    registered_style: body
"""


def _scaffold_minimal(target: Path, project_name: str) -> list[str]:
    # A JSON-quoted string is a YAML string even for names like "true" or "A: B".
    quoted_name = json.dumps(project_name, ensure_ascii=False)
    files: dict[str, str] = {
        "atomdocs.yaml": (
            'schema_version: "2"\n'
            "domain: ./domain.py:plugin\n\n"
            "records:\n"
            "  project: data/project.yaml\n\n"
            "content:\n"
            "  entry_draft: document\n"
            "  drafts:\n"
            "    document:\n"
            f"      title: {quoted_name}\n"
            "      source: drafts/document/content.md\n\n"
            "presentations:\n"
            "  docx:\n"
            "    target_format: docx\n"
            "    renderer: docx\n"
            "    output: dist/report.docx\n"
            "    style_architecture: docx\n"
            "    layout:\n"
            "      page_size: A4\n"
            "      orientation: portrait\n"
            "      native_slots:\n"
            "        - mode: range\n"
            "          from_block: title\n"
            "          through_block: summary-body\n"
            "          target_start: content-anchor\n"
            "          target_end: content-anchor\n"
            "    options:\n"
            "      east_asia_font: Noto Sans CJK SC\n"
            "      subset_embedded_fonts: true\n"
            "      embedded_fonts:\n"
            "        - family: Noto Sans CJK SC\n"
            "          style: regular\n"
            "          source: builtin:noto-sans-cjk-sc-regular\n"
            "        - family: Noto Sans CJK SC\n"
            "          style: bold\n"
            "          source: builtin:noto-sans-cjk-sc-bold\n"
            "      required_fonts: [Noto Sans CJK SC]\n"
            "      update_fields: false\n"
            "  pdf:\n"
            "    target_format: pdf\n"
            "    renderer: pdf\n"
            "    output: dist/report.pdf\n"
            "    style_architecture: pdf\n"
            "    layout:\n"
            "      page_size: A4\n"
            "      orientation: portrait\n"
            "      native_slots:\n"
            "        - mode: range\n"
            "          from_block: title\n"
            "          through_block: summary-body\n"
            "          target_start: content-anchor\n"
            "          target_end: content-anchor\n"
            "    options:\n"
            "      engine: auto\n"
            "      east_asia_font: Noto Sans CJK SC\n"
            "      subset_embedded_fonts: true\n"
            "      embedded_fonts:\n"
            "        - family: Noto Sans CJK SC\n"
            "          style: regular\n"
            "          source: builtin:noto-sans-cjk-sc-regular\n"
            "        - family: Noto Sans CJK SC\n"
            "          style: bold\n"
            "          source: builtin:noto-sans-cjk-sc-bold\n"
            "      required_fonts: [Noto Sans CJK SC]\n"
            "      update_fields: false\n"
            "  markdown:\n"
            "    target_format: markdown\n"
            "    renderer: markdown\n"
            "    output: dist/report.md\n"
            "    style_architecture: markdown\n\n"
            "channels:\n"
            "  formal-delivery:\n"
            "    version: \"1\"\n"
            "    presentations:\n"
            "      - docx\n"
            "      - pdf\n"
            "    default: docx\n\n"
            "style_architectures:\n"
            "  markdown:\n"
            "    target_format: markdown\n"
            "    registered_styles: presentation/markdown.styles.yaml\n"
            "    bindings: presentation/common.bindings.yaml\n"
            "  docx:\n"
            "    target_format: docx\n"
            "    registered_styles: presentation/docx.styles.yaml\n"
            "    bindings: presentation/common.bindings.yaml\n"
            "    template: presentation/docx/template.docx\n"
            "    native_bindings: presentation/docx/bindings.yaml\n"
            "  pdf:\n"
            "    target_format: pdf\n"
            "    registered_styles: presentation/pdf.styles.yaml\n"
            "    bindings: presentation/common.bindings.yaml\n"
            "    template: presentation/docx/template.docx\n"
            "    native_bindings: presentation/docx/bindings.yaml\n\n"
            "policy:\n"
            "  config: policy.yaml\n"
        ),
        "domain.py": (
            "from decimal import Decimal\n"
            "from pathlib import Path\n\n"
            "from pydantic import BaseModel, Field, computed_field, model_validator\n\n"
            "from atomdocs import DomainPlugin\n\n\n"
            "class Project(BaseModel):\n"
            "    name: str = Field(min_length=1)\n"
            "    owner: str = Field(min_length=1)\n"
            "    estimated_capex_ten_thousand_cny: Decimal = Field(gt=0)\n"
            "    approved_budget_ten_thousand_cny: Decimal = Field(gt=0)\n\n"
            "    @computed_field(\n"
            '        json_schema_extra={"atomdocs_derivation": {\n'
            '            "operator": "divide",\n'
            '            "operands": [{"field": "estimated_capex_ten_thousand_cny"}, {"field": "approved_budget_ten_thousand_cny"}],\n'
            '            "unit": "ratio",\n'
            '            "implementation_version": "budget-ratio/v1",\n'
            "        }}\n"
            "    )\n"
            "    @property\n"
            "    def budget_utilization_ratio(self) -> Decimal:\n"
            "        return self.estimated_capex_ten_thousand_cny / self.approved_budget_ten_thousand_cny\n\n"
            "    @computed_field\n"
            "    @property\n"
            "    def budget_utilization_pct(self) -> Decimal:\n"
            '        return (self.budget_utilization_ratio * Decimal("100")).quantize(Decimal("0.01"))\n\n'
            '    @model_validator(mode="after")\n'
            '    def capex_within_budget(self) -> "Project":\n'
            "        if self.estimated_capex_ten_thousand_cny > self.approved_budget_ten_thousand_cny:\n"
            '            raise ValueError("estimated_capex_ten_thousand_cny exceeds approved_budget_ten_thousand_cny")\n'
            "        return self\n\n\n"
            "ROOT = Path(__file__).parent\n\n"
            "plugin = DomainPlugin(\n"
            '    id="minimal-project",\n'
            '    models={"project": Project},\n'
            '    policy_paths=(ROOT / "policies",),\n'
            ")\n"
        ),
        "data/project.yaml": (
            f"name: {quoted_name}\n"
            "owner: 信科咨询与算力规划团队\n"
            "estimated_capex_ten_thousand_cny: 1200.00\n"
            "approved_budget_ten_thousand_cny: 1500.00\n"
        ),
        "policy.yaml": "budget:\n  max_utilization_pct: 100.0\n",
        "policies/test_project_policy.py": (
            "import pytest\n\n\n"
            "@pytest.mark.atomdocs_policy(\n"
            '    id="PROJ-BUDGET-UTILIZATION",\n'
            '    title="估算投资不得超过批复预算上限",\n'
            '    explanation="估算总投资与批复预算的占比不得高于策略上限。",\n'
            '    severity="error",\n'
            '    disposition="block",\n'
            '    subject="project",\n'
            ")\n"
            "def test_budget_utilization(instances, policy_config):\n"
            '    proj = instances["project"]\n'
            '    limit = policy_config["budget"]["max_utilization_pct"]\n'
            "    assert float(proj.budget_utilization_pct) <= float(limit)\n"
        ),
        "drafts/document/content.md": (
            "<!-- atomdocs: id=title role=document-title -->\n"
            "# [[project.name]]\n\n"
            "<!-- atomdocs: id=summary-heading role=section-heading -->\n"
            "## 项目投资概览\n\n"
            "<!-- atomdocs: id=summary-body role=body -->\n"
            "责任团队：[[project.owner]]；估算投资 [[project.estimated_capex_ten_thousand_cny]] 万元，"
            "批复预算 [[project.approved_budget_ten_thousand_cny]] 万元，"
            "预算使用率 [[project.budget_utilization_pct]]%。\n"
        ),
        "presentation/markdown.styles.yaml": _MARKDOWN_STYLES_YAML,
        "presentation/common.bindings.yaml": _COMMON_BINDINGS_YAML,
        "presentation/docx.styles.yaml": _DOCX_STYLES_YAML,
        "presentation/pdf.styles.yaml": _DOCX_STYLES_YAML.replace("target_format: docx", "target_format: pdf", 1),
        "presentation/docx/bindings.yaml": _DOCX_BINDINGS_YAML,
    }
    created: list[str] = []
    for rel, text in files.items():
        _write_text(target / rel, text)
        created.append(rel)
    _write_minimal_docx_template(target / "presentation/docx/template.docx")
    created.append("presentation/docx/template.docx")
    return sorted(created)


def _require_template_formats(template: str) -> None:
    """The bundled template promises all three outputs, including in MCP."""
    for identity in ("markdown", "docx", "pdf"):
        try:
            target = load_target_format(identity)
            renderer = load_renderer(identity)
            if target.id not in renderer.target_formats:
                raise PresentationError(
                    f"Renderer {renderer.name!r} does not support {identity!r}"
                )
        except AtomDocsError as exc:
            cause = exc.diagnostic
            count = cause.details.get("provider_count")
            if count == 0:
                hint = "Install atomdocs-cli[scaffold] in the active environment."
            elif count is not None and count > 1:
                hint = "Keep only one provider for this entry point."
            else:
                hint = "Check the installed renderer and its dependencies."
            raise PresentationError(
                f"Template {template!r} requires {identity!r}. {cause.message} {hint}",
                code=cause.code,
                subject=identity,
                phase="init",
                details={
                    **cause.details,
                    "template": template,
                    "target_format": identity,
                    "hint": hint,
                },
            ) from exc


def init_project(
    target_dir: Path,
    *,
    template: str = "minimal",
    project_name: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Initialize a runnable AtomDocs v2 project from a canonical template."""
    if template not in SUPPORTED_TEMPLATES:
        raise ValueError(
            f"Unsupported template {template!r}; expected one of {SUPPORTED_TEMPLATES}"
        )
    resolved = target_dir.expanduser().resolve()
    manifest_path = resolved / "atomdocs.yaml"
    if manifest_path.exists() and not force:
        raise FileExistsError(
            f"AtomDocs project already exists at {resolved}; pass force=true to overwrite"
        )
    _require_template_formats(template)
    resolved.mkdir(parents=True, exist_ok=True)
    name = (project_name or resolved.name).strip() or "atomdocs-project"
    created = _scaffold_minimal(resolved, name)
    return {
        "status": "initialized",
        "project": str(resolved),
        "project_name": name,
        "template": template,
        "file_count": len(created),
        "files": created,
    }
