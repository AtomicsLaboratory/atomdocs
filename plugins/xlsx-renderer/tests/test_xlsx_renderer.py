"""Tests for the production AtomDocs XLSX renderer plugin."""

from __future__ import annotations

import io
from pathlib import Path

from openpyxl import load_workbook
import pytest

from atomdocs import Block, BlockGraph, Content, PresentationError, PresentationProfile, RenderRequest
from atomdocs.presentation_lowering import lower_content
from atomdocs.presentation_models import PhysicalStyle, SemanticStyle, StyleBinding
from atomdocs_xlsx_renderer import TARGET_FORMAT, XlsxRenderer


def _make_request(
    blocks: tuple[Block, ...],
    tmp_path: Path,
    options: dict[str, object] | None = None,
) -> RenderRequest:
    doc = Block("document", "document", "document", None, 0)
    graph = BlockGraph("document", (doc, *blocks))
    content = Content(
        template_id="tpl",
        template_version="1",
        slot_bindings=(),
        resources=(),
        generation_results=(),
        graph=graph,
        fingerprint="sha256:test",
    )
    kinds = ("heading", "paragraph", "code", "unordered_list", "ordered_list", "table", "media")
    sem = tuple(SemanticStyle(id=k, element_types=(k,), intents={}, required_capabilities=()) for k in kinds)
    phys = tuple(PhysicalStyle(semantic_style=k, target_format="xlsx", native_id=k, properties={}) for k in kinds)
    binds = tuple(StyleBinding(selector=f"kind:{k}", semantic_style=k) for k in kinds)
    profile = PresentationProfile(
        id="xlsx",
        version="1",
        target_format=TARGET_FORMAT,
        renderer="xlsx",
        output=tmp_path / "tables.xlsx",
        fingerprint="sha256:profile",
        template=None,
        template_fingerprint=None,
        style_source=tmp_path / "styles.yaml",
        style_fingerprint="sha256:styles",
        binding_source=tmp_path / "bindings.yaml",
        binding_fingerprint="sha256:bindings",
        normalized_style_source=None,
        normalized_style_fingerprint=None,
        native_binding_source=None,
        native_binding_fingerprint=None,
        semantic_styles=sem,
        physical_styles=phys,
        style_bindings=binds,
        native_bindings=(),
        layout={},
        options=options or {},
    )
    lowered = lower_content(content, profile)
    return RenderRequest(
        content=content,
        profile=profile,
        project_root=tmp_path,
        lowered=lowered,
        publication_metadata=(("title", "某可研项目"),),
    )


def test_xlsx_renderer_creates_index_sheets_and_sum_formulas(tmp_path: Path) -> None:
    blocks = (
        Block("signoff", "signoff", "table", "document", 1, rows=(("签字", "张三"),)),
        Block("h1", "h1", "heading", "document", 2, text="投资估算", depth=1),
        Block("cap1", "cap1", "paragraph", "h1", 3, role="caption", text="表 9-1 项目投资估算表"),
        Block(
            "t1",
            "t1",
            "table",
            "h1",
            4,
            rows=(
                ("序号", "费用项", "单价", "工作量(人天)", "投资(万元)", "占比"),
                ("1", "软件开发", "0.25", "100", "25.00", "50.0%"),
                ("2", "系统集成", "0.25", "100", "25.00", "50.0%"),
                ("合计", "项目总计", "0.50", "200", "50.00", "100.0%"),
            ),
        ),
    )
    req = _make_request(blocks, tmp_path, options={"exclude_blocks": ["signoff"], "auto_formulas": True})
    doc1 = XlsxRenderer().render(req)
    doc2 = XlsxRenderer().render(req)
    assert doc1.fingerprint == doc2.fingerprint

    wb = load_workbook(io.BytesIO(doc1.payload), data_only=False)
    assert wb.sheetnames[0] == "目录索引"
    assert len(wb.sheetnames) == 2
    assert wb["目录索引"]["B4"].hyperlink is not None

    ws = wb[wb.sheetnames[1]]
    # 单价列 (C) is non-summable -> kept numeric, not SUM
    assert ws["C6"].value == 0.5
    # 工作量 (D) and 投资 (E) -> upgraded to real SUM formulas
    assert ws["D6"].value == "=SUM(D4:D5)"
    assert ws["E6"].value == "=SUM(E4:E5)"
    # 占比 (F) is non-summable header -> kept as 1.0 (100%)
    assert ws["F6"].value == 1.0


def test_xlsx_renderer_rejects_empty_tables(tmp_path: Path) -> None:
    blocks = (Block("p1", "p1", "paragraph", "document", 1, text="无表格"),)
    req = _make_request(blocks, tmp_path)
    with pytest.raises(PresentationError, match="no table blocks"):
        XlsxRenderer().render(req)
