import pytest

from atomdocs import (
    ContentError,
    MaterialTableCell,
    MaterialTarget,
    MaterialTextSpan,
    parse_inline_references,
    parse_transclusion_target,
    render_block_tree_markdown,
    update_block_tree_from_markdown,
)


def test_material_target_parses_precise_fragment_projections() -> None:
    text = parse_transclusion_target("material:brief#paragraph:7::text[2:12]")
    cell = parse_transclusion_target("material:brief#table:3::cell[4,1]")

    assert text == MaterialTarget("brief", "paragraph:7", MaterialTextSpan(2, 12))
    assert text.canonical == "material:brief#paragraph:7::text[2:12]"
    assert text.fragment.canonical == "material:brief#paragraph:7"
    assert cell == MaterialTarget("brief", "table:3", MaterialTableCell(4, 1))
    assert cell.canonical == "material:brief#table:3::cell[4,1]"


@pytest.mark.parametrize(
    "target",
    [
        "material:brief#paragraph:7::text[3:3]",
        "material:brief#paragraph:7::text[5:2]",
        "material:brief#table:3::cell[-1,0]",
        "material:brief#table:3::unknown[0]",
    ],
)
def test_material_target_rejects_invalid_fragment_projections(target: str) -> None:
    with pytest.raises(ContentError, match="QG-CONTENT-SOURCE-REFERENCE"):
        parse_transclusion_target(target)


def test_inline_reference_parser_preserves_direction_and_occurrence_ranges() -> None:
    parsed = parse_inline_references(
        "参见[[project.schedule.launch_date|启动日期]]，计划于"
        "[[7月中旬 -> project.schedule.launch_date]]启动。"
    )

    assert parsed.text == "参见启动日期，计划于7月中旬启动。"
    assert [
        (
            reference.kind,
            reference.text,
            reference.target,
            reference.start,
            reference.end,
        )
        for reference in parsed.references
    ] == [
        ("wiki", "启动日期", "project.schedule.launch_date", 2, 6),
        ("reverse-wiki", "7月中旬", "project.schedule.launch_date", 10, 14),
    ]


def test_wiki_link_resolves_current_value_while_reverse_link_preserves_authored_text() -> None:
    context = {
        "project.schedule.launch_date": "2026-07-12",
    }
    parsed = parse_inline_references(
        "当前值[[project.schedule.launch_date]]，"
        "作者表达[[7月中旬 -> project.schedule.launch_date]]。",
        resolve=context.__getitem__,
    )

    assert parsed.text == "当前值2026-07-12，作者表达7月中旬。"
    assert [reference.text for reference in parsed.references] == [
        "2026-07-12",
        "7月中旬",
    ]


@pytest.mark.parametrize(
    "source",
    [
        "[[",
        "]]",
        "[[]]",
        "[[|标签]]",
        "[[target|]]",
        "[[ -> target]]",
        "[[正文 -> target|标签]]",
        "[[[[target]]]]",
    ],
)
def test_inline_reference_parser_rejects_invalid_or_ambiguous_source(
    source: str,
) -> None:
    with pytest.raises(ContentError, match="QG-CONTENT-REFERENCE"):
        parse_inline_references(source)


def test_markdown_projection_hides_block_tree_details() -> None:
    document = {
        "schema_version": "1",
        "template_id": "report",
        "blocks": [
            {
                "id": "title",
                "parent_id": "document",
                "kind": "heading",
                "role": "chapter-heading",
                "mode": "fixed",
                "content": "可研报告",
            },
            {
                "id": "summary",
                "parent_id": "title",
                "kind": "paragraph",
                "role": "summary",
                "mode": "parametric",
                "content": "项目名称：[[project.name]]",
            },
            {
                "id": "items",
                "parent_id": "title",
                "kind": "unordered_list",
                "role": "list",
                "mode": "parametric",
                "content": (
                    "[[第一项 -> project.items.0]]\n"
                    "[[第二项 -> project.items.1]]"
                ),
            },
            {
                "id": "details",
                "parent_id": "title",
                "kind": "heading",
                "role": "section-heading",
                "mode": "fixed",
                "content": "项目细节",
            },
            {
                "id": "detail-body",
                "parent_id": "details",
                "kind": "paragraph",
                "role": "paragraph",
                "mode": "fixed",
                "content": "保留段落",
            },
        ],
    }

    source = render_block_tree_markdown(document)

    assert source == (
        "# 可研报告\n\n"
        "项目名称：[[project.name]]\n\n"
        "- [[第一项 -> project.items.0]]\n"
        "- [[第二项 -> project.items.1]]\n\n"
        "## 项目细节\n\n"
        "保留段落\n"
    )
    assert "parent_id" not in source
    assert "role:" not in source
    assert "mode:" not in source


def test_markdown_update_preserves_matching_block_identity_and_metadata() -> None:
    document = {
        "schema_version": "1",
        "template_id": "report",
        "blocks": [
            {
                "id": "title",
                "parent_id": "document",
                "kind": "heading",
                "role": "chapter-heading",
                "mode": "fixed",
                "content": "可研报告",
            },
            {
                "id": "summary",
                "parent_id": "title",
                "kind": "paragraph",
                "role": "summary",
                "mode": "parametric",
                "content": "项目名称：[[project.name]]",
            },
            {
                "id": "items",
                "parent_id": "title",
                "kind": "unordered_list",
                "role": "list",
                "mode": "parametric",
                "content": (
                    "[[第一项 -> project.items.0]]\n"
                    "[[第二项 -> project.items.1]]"
                ),
            },
            {
                "id": "details",
                "parent_id": "title",
                "kind": "heading",
                "role": "section-heading",
                "mode": "fixed",
                "content": "项目细节",
            },
            {
                "id": "detail-body",
                "parent_id": "details",
                "kind": "paragraph",
                "role": "paragraph",
                "mode": "fixed",
                "content": "保留段落",
            },
        ],
    }
    edited = render_block_tree_markdown(document).replace(
        "项目名称：[[project.name]]",
        "项目代号：[[project.name]]",
    ).replace(
        "## 项目细节\n\n",
        "## 项目细节\n\n新增段落\n\n",
    )

    updated = update_block_tree_from_markdown(document, edited)
    blocks = updated["blocks"]
    by_id = {block["id"]: block for block in blocks}

    assert by_id["summary"]["content"] == "项目代号：[[project.name]]"
    assert by_id["summary"]["role"] == "summary"
    assert by_id["summary"]["mode"] == "parametric"
    assert by_id["items"]["content"] == (
        "[[第一项 -> project.items.0]]\n"
        "[[第二项 -> project.items.1]]"
    )
    assert by_id["detail-body"]["content"] == "保留段落"
    inserted = next(block for block in blocks if block["content"] == "新增段落")
    assert inserted["id"].startswith("block-")
    assert inserted["parent_id"] == "details"
    assert render_block_tree_markdown(updated) == edited

    saved_again = update_block_tree_from_markdown(updated, edited)
    assert [block["id"] for block in saved_again["blocks"]] == [
        block["id"] for block in blocks
    ]


def test_markdown_projection_round_trips_fenced_code_block_language() -> None:
    document = {
        "schema_version": "1",
        "template_id": "report",
        "blocks": [
            {
                "id": "object-snapshot",
                "parent_id": "document",
                "kind": "code",
                "role": "object-snapshot",
                "mode": "fixed",
                "language": "yaml",
                "content": 'id: "budget:approved"\nvalue: 335',
            }
        ],
    }
    source = render_block_tree_markdown(document)

    assert source == '```yaml\nid: "budget:approved"\nvalue: 335\n```\n'
    updated = update_block_tree_from_markdown(document, source)
    assert updated["blocks"][0] == document["blocks"][0]


def test_markdown_projection_round_trips_standalone_block_transclusion() -> None:
    document = {
        "schema_version": "1",
        "template_id": "report",
        "blocks": [
            {
                "id": "shared-summary",
                "parent_id": "document",
                "kind": "transclusion",
                "role": None,
                "mode": "transcluded",
                "content": "",
                "target": "block:appendix#risk-summary",
            }
        ],
    }

    source = render_block_tree_markdown(document)

    assert source == "![[block:appendix#risk-summary]]\n"
    updated = update_block_tree_from_markdown(document, source)
    assert updated["blocks"][0] == document["blocks"][0]


def test_inline_block_transclusion_is_not_misparsed_as_reverse_wiki_link() -> None:
    with pytest.raises(ContentError, match="QG-CONTENT-TRANSCLUSION"):
        parse_inline_references(
            "风险说明：![[block:appendix#risk-summary]]"
        )


def _generated_document(
    generator: str,
    instruction: str,
    segment_id: str | None = None,
    accepted: bool = False,
) -> dict:
    generation = {
        "generator": generator,
        "instruction": instruction,
        "scope": {"slots": [], "blocks": [], "resources": [], "diagnostics": []},
        "output_kind": "prose",
        "review": "required",
    }
    if segment_id is not None:
        generation["segment_id"] = segment_id
    if accepted:
        generation["accepted_result"] = {"value": "生成文本"}
    return generation


def test_markdown_projection_renders_generation_region_anchors() -> None:
    document = {
        "schema_version": "1",
        "template_id": "report",
        "blocks": [
            {
                "id": "title",
                "parent_id": "document",
                "kind": "heading",
                "role": "chapter-heading",
                "mode": "fixed",
                "content": "可研报告",
            },
            {
                "id": "gen-a",
                "parent_id": "title",
                "kind": "paragraph",
                "role": "summary",
                "mode": "generated",
                "content": "生成摘要文本",
                "generation": _generated_document("summary", "写摘要"),
            },
            {
                "id": "gen-b",
                "parent_id": "title",
                "kind": "paragraph",
                "role": "paragraph",
                "mode": "generated",
                "content": "生成正文第二段",
                "generation": _generated_document("summary", "写摘要"),
            },
            {
                "id": "tail",
                "parent_id": "title",
                "kind": "paragraph",
                "role": "paragraph",
                "mode": "fixed",
                "content": "保留段落",
            },
        ],
    }

    source = render_block_tree_markdown(document)

    assert source == (
        "# 可研报告\n\n"
        "<!-- @gen:gen-a:start -->\n\n"
        "生成摘要文本\n\n生成正文第二段\n\n"
        "<!-- @gen:gen-a:end -->\n\n"
        "保留段落\n"
    )


def test_markdown_update_restores_generation_region_identity_from_anchor() -> None:
    document = {
        "schema_version": "1",
        "template_id": "report",
        "blocks": [
            {
                "id": "gen-a",
                "parent_id": "document",
                "kind": "paragraph",
                "role": "summary",
                "mode": "generated",
                "content": "生成摘要文本",
                "generation": _generated_document("summary", "写摘要"),
            },
            {
                "id": "gen-b",
                "parent_id": "document",
                "kind": "paragraph",
                "role": "paragraph",
                "mode": "generated",
                "content": "生成正文第二段",
                "generation": _generated_document("summary", "写摘要"),
            },
        ],
    }
    source = render_block_tree_markdown(document)

    updated = update_block_tree_from_markdown(document, source)

    assert [block["id"] for block in updated["blocks"]] == ["gen-a", "gen-b"]
    assert all(block["mode"] == "generated" for block in updated["blocks"])
    saved_again = update_block_tree_from_markdown(updated, source)
    assert [block["id"] for block in saved_again["blocks"]] == ["gen-a", "gen-b"]


def test_markdown_update_keeps_region_identity_after_author_edit() -> None:
    document = {
        "schema_version": "1",
        "template_id": "report",
        "blocks": [
            {
                "id": "gen-a",
                "parent_id": "document",
                "kind": "paragraph",
                "role": "summary",
                "mode": "generated",
                "content": "生成摘要文本",
                "generation": _generated_document("summary", "写摘要"),
            },
        ],
    }
    edited = render_block_tree_markdown(document).replace(
        "生成摘要文本",
        "作者改写后的摘要文本",
    )

    updated = update_block_tree_from_markdown(document, edited)

    assert [block["id"] for block in updated["blocks"]] == ["gen-a"]
    assert updated["blocks"][0]["content"] == "作者改写后的摘要文本"


def test_markdown_update_restores_region_blocks_from_registry() -> None:
    document = {
        "schema_version": "1",
        "template_id": "report",
        "blocks": [
            {
                "id": "b1",
                "parent_id": "document",
                "kind": "paragraph",
                "role": "paragraph",
                "mode": "generated",
                "content": "甲",
                "generation": _generated_document("g", "x", segment_id="seg-01"),
            },
            {
                "id": "b2",
                "parent_id": "document",
                "kind": "paragraph",
                "role": "paragraph",
                "mode": "generated",
                "content": "乙",
                "generation": _generated_document("g", "x", segment_id="seg-01"),
            },
        ],
    }
    source = render_block_tree_markdown(document)

    updated = update_block_tree_from_markdown(
        document,
        source,
        segment_registry={"seg-01": {"block_ids": ["b1", "b2"]}},
    )

    assert [block["id"] for block in updated["blocks"]] == ["b1", "b2"]


def test_markdown_projection_rejects_malformed_segment_anchors() -> None:
    with pytest.raises(ContentError, match="has no closing end anchor"):
        update_block_tree_from_markdown(
            {
                "schema_version": "1",
                "template_id": "report",
                "blocks": [],
            },
            "# 标题\n\n<!-- @gen:seg-01:start -->\n\n正文\n",
        )
    with pytest.raises(ContentError, match="has no matching start anchor"):
        update_block_tree_from_markdown(
            {
                "schema_version": "1",
                "template_id": "report",
                "blocks": [],
            },
            "# 标题\n\n<!-- @gen:seg-01:end -->\n\n正文\n",
        )
