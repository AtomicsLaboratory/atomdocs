"""Production Excel (XLSX) workbook renderer for AtomDocs Content."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import io
import re
import zipfile
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from atomdocs import Block, PresentationError, RenderRequest, TargetDocument, TargetFormat, target_document


TARGET_FORMAT = TargetFormat(
    id="xlsx",
    mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    extension=".xlsx",
    capabilities=frozenset(
        {
            "document",
            "heading",
            "paragraph",
            "code",
            "list",
            "table",
            "media",
            "spreadsheet",
        }
    ),
)

_INVALID_SHEET_CHARS = re.compile(r"[\[\]:*?/\\]")
_NUMBER_RE = re.compile(r"^[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$")
_PERCENT_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?%$")
_SUMMARY_ROW_KEYWORDS = ("合计", "总计", "小计", "总投资", "费用总计", "汇总")
_NON_SUM_HEADER_HINTS = ("序号", "编号", "单价", "税率", "占比", "比例", "系数", "费率", "年限", "年份", "日期", "版本")

_HEADER_FILL = PatternFill("solid", fgColor="1B4965")
_TITLE_FILL = PatternFill("solid", fgColor="EAF2F8")
_ZEBRA_FILL = PatternFill("solid", fgColor="F7FAFC")
_TOTAL_FILL = PatternFill("solid", fgColor="E2EEF8")
_THIN_SIDE = Side(border_style="thin", color="CBD5E1")
_MEDIUM_BOTTOM = Side(border_style="medium", color="1B4965")
_CELL_BORDER = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_THIN_SIDE, bottom=_THIN_SIDE)
_TOTAL_BORDER = Border(left=_THIN_SIDE, right=_THIN_SIDE, top=_MEDIUM_BOTTOM, bottom=_MEDIUM_BOTTOM)


@dataclass(frozen=True, slots=True)
class _ExtractedTable:
    index: int
    block: Block
    title: str
    section: str
    sheet_name: str


@dataclass(frozen=True, slots=True)
class XlsxRenderer:
    """Compile AtomDocs Content tables into a deterministic, formula-backed XLSX workbook."""

    name: str = "xlsx"
    version: str = "1.0.0a1"
    target_formats: frozenset[str] = frozenset({"xlsx"})
    capabilities: frozenset[str] = TARGET_FORMAT.capabilities

    def render(self, request: RenderRequest) -> TargetDocument:
        if request.profile.template is not None:
            raise PresentationError("XLSX Profile uses declarative options without a binary template")
        options = _parse_options(request.profile.options)
        tables = _extract_tables(
            request.content.blocks,
            options["include_blocks"],
            options["exclude_blocks"],
        )
        if not tables:
            raise PresentationError(
                "XLSX renderer found no table blocks in compiled Content"
            )

        wb = Workbook()
        wb.properties.creator = "AtomDocs"
        wb.properties.lastModifiedBy = "AtomDocs"
        wb.properties.created = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        wb.properties.modified = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        meta = dict(request.publication_metadata)
        if meta.get("title"):
            wb.properties.title = meta["title"]
        if meta.get("subject"):
            wb.properties.subject = meta["subject"]

        index_ws = wb.active
        assert index_ws is not None
        if options["include_index_sheet"]:
            index_ws.title = "目录索引"
            _populate_index_sheet(
                index_ws,
                tables,
                workbook_title=options["workbook_title"]
                or meta.get("title")
                or _default_title(request.content.blocks),
            )
        else:
            wb.remove(index_ws)

        for item in tables:
            ws = wb.create_sheet(title=item.sheet_name)
            _populate_table_sheet(
                ws,
                item,
                auto_formulas=options["auto_formulas"],
                font_name=options["font_name"],
            )

        raw = io.BytesIO()
        wb.save(raw)
        payload = _normalize_zip(raw.getvalue())
        assert request.lowered is not None
        return target_document(
            "xlsx",
            "spreadsheetml-package",
            payload,
            request.lowered.fingerprint,
            request.publication_metadata,
        )


def _parse_options(raw: dict[str, Any]) -> dict[str, Any]:
    unknown = set(raw) - {
        "auto_formulas",
        "include_index_sheet",
        "workbook_title",
        "font_name",
        "include_blocks",
        "exclude_blocks",
    }
    if unknown:
        raise PresentationError(f"unknown XLSX renderer options: {sorted(unknown)}")
    auto_formulas = raw.get("auto_formulas", True)
    if not isinstance(auto_formulas, bool):
        raise PresentationError("XLSX renderer auto_formulas must be a boolean")
    include_index_sheet = raw.get("include_index_sheet", True)
    if not isinstance(include_index_sheet, bool):
        raise PresentationError("XLSX renderer include_index_sheet must be a boolean")
    workbook_title = raw.get("workbook_title", "")
    if not isinstance(workbook_title, str):
        raise PresentationError("XLSX renderer workbook_title must be a string")
    font_name = raw.get("font_name", "Microsoft YaHei")
    if not isinstance(font_name, str) or not font_name.strip():
        raise PresentationError("XLSX renderer font_name must be a non-empty string")
    include_blocks = _parse_block_id_list(raw.get("include_blocks"), "include_blocks")
    exclude_blocks = _parse_block_id_list(raw.get("exclude_blocks"), "exclude_blocks")
    return {
        "auto_formulas": auto_formulas,
        "include_index_sheet": include_index_sheet,
        "workbook_title": workbook_title.strip(),
        "font_name": font_name.strip(),
        "include_blocks": include_blocks,
        "exclude_blocks": exclude_blocks,
    }


def _parse_block_id_list(value: Any, name: str) -> tuple[str, ...] | None:
    if value is None:
        return None
    if (
        isinstance(value, (str, bytes))
        or not isinstance(value, (list, tuple))
        or any(not isinstance(item, str) or not item.strip() for item in value)
    ):
        raise PresentationError(
            f"XLSX renderer {name} must be a list of non-empty block ids"
        )
    return tuple(item.strip() for item in value)


def _default_title(blocks: tuple[Block, ...]) -> str:
    for block in blocks:
        if block.kind == "heading" and block.text.strip():
            return block.text.strip()
    return "配套数据附表"


def _extract_tables(
    blocks: tuple[Block, ...],
    include_blocks: tuple[str, ...] | None,
    exclude_blocks: tuple[str, ...] | None = None,
) -> list[_ExtractedTable]:
    allowed = set(include_blocks) if include_blocks is not None else None
    excluded = set(exclude_blocks) if exclude_blocks is not None else set()
    current_heading = "正文"
    prev_caption = ""
    used_names: set[str] = {"目录索引"}
    tables: list[_ExtractedTable] = []

    for block in blocks:
        if block.kind == "heading":
            current_heading = block.text.strip() or current_heading
            prev_caption = ""
            continue
        if block.kind == "paragraph":
            text = block.text.strip()
            if block.role == "caption" or re.match(r"^表\s*[\d一二三四五六七八九十\-–—.]+", text):
                prev_caption = text
            else:
                prev_caption = ""
            continue
        if block.kind != "table":
            prev_caption = ""
            continue
        if block.id in excluded:
            prev_caption = ""
            continue
        if allowed is not None and block.id not in allowed:
            prev_caption = ""
            continue
        if not block.rows or not block.rows[0]:
            prev_caption = ""
            continue
        idx = len(tables) + 1
        title = prev_caption or current_heading or block.id
        sheet_name = _unique_sheet_name(f"表{idx:02d}-{title}", used_names)
        used_names.add(sheet_name)
        tables.append(
            _ExtractedTable(
                index=idx,
                block=block,
                title=title,
                section=current_heading,
                sheet_name=sheet_name,
            )
        )
        prev_caption = ""
    return tables


def _unique_sheet_name(raw: str, used: set[str]) -> str:
    cleaned = _INVALID_SHEET_CHARS.sub("-", raw).strip("'")
    cleaned = re.sub(r"\s+", " ", cleaned).strip() or "Sheet"
    base = cleaned[:31]
    candidate = base
    suffix = 2
    while candidate in used:
        tag = f"({suffix})"
        candidate = f"{base[: 31 - len(tag)]}{tag}"
        suffix += 1
    return candidate


def _populate_index_sheet(ws: Any, tables: list[_ExtractedTable], *, workbook_title: str) -> None:
    font_name = "Microsoft YaHei"
    ws.merge_cells("A1:F1")
    ws["A1"] = f"{workbook_title} — 配套数据附表目录"
    ws["A1"].font = Font(name=font_name, size=14, bold=True, color="1B4965")
    ws["A1"].fill = _TITLE_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 30

    headers = ("序号", "工作表名称", "附表标题", "所属章节", "数据行数", "列数")
    ws.row_dimensions[3].height = 24
    for col_idx, text in enumerate(headers, start=1):
        cell = ws.cell(row=3, column=col_idx, value=text)
        cell.font = Font(name=font_name, size=10, bold=True, color="FFFFFF")
        cell.fill = _HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = _CELL_BORDER

    for offset, item in enumerate(tables, start=1):
        row_num = 3 + offset
        ws.row_dimensions[row_num].height = 22
        data_rows = max(0, len(item.block.rows) - 1)
        col_count = len(item.block.rows[0])
        values = (offset, item.sheet_name, item.title, item.section, data_rows, col_count)
        for col_idx, value in enumerate(values, start=1):
            cell = ws.cell(row=row_num, column=col_idx, value=value)
            cell.font = Font(name=font_name, size=10)
            if offset % 2 == 0:
                cell.fill = _ZEBRA_FILL
            cell.border = _CELL_BORDER
            cell.alignment = Alignment(
                horizontal="center" if col_idx in (1, 5, 6) else "left",
                vertical="center",
                wrap_text=True,
            )
            if col_idx == 2:
                safe_sheet = item.sheet_name.replace("'", "''")
                cell.hyperlink = f"#'{safe_sheet}'!A1"
                cell.font = Font(name=font_name, size=10, color="0B63CE", underline="single")

    widths = (8, 28, 38, 30, 12, 10)
    for col_idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = width
    ws.freeze_panes = "A4"
    _configure_print(ws)


def _populate_table_sheet(
    ws: Any,
    item: _ExtractedTable,
    *,
    auto_formulas: bool,
    font_name: str,
) -> None:
    rows = item.block.rows
    col_count = len(rows[0])
    last_col_letter = get_column_letter(col_count)

    # Row 1: Table title banner
    ws.merge_cells(f"A1:{last_col_letter}1")
    ws["A1"] = item.title
    ws["A1"].font = Font(name=font_name, size=12, bold=True, color="1B4965")
    ws["A1"].fill = _TITLE_FILL
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[1].height = 28

    # Row 2: Section metadata + back link
    ws["A2"] = f"所属章节：{item.section}（Block ID: {item.block.id}）"
    ws["A2"].font = Font(name=font_name, size=9, italic=True, color="64748B")
    ws.row_dimensions[2].height = 18

    header_row_idx = 3
    headers = tuple(_strip_inline_markers(cell) for cell in rows[0])
    ws.row_dimensions[header_row_idx].height = 24
    for col_idx, header_text in enumerate(headers, start=1):
        cell = ws.cell(row=header_row_idx, column=col_idx, value=header_text)
        cell.font = Font(name=font_name, size=10, bold=True, color="FFFFFF")
        cell.fill = _HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = _CELL_BORDER

    # Parse body cells first to detect numeric columns and valid SUM summary rows
    body_rows = rows[1:]
    parsed_grid: list[list[tuple[Any, str | None]]] = []
    for raw_row in body_rows:
        parsed_grid.append([_parse_cell_value(_strip_inline_markers(val)) for val in raw_row])

    segment_start_idx = 0
    for r_offset, parsed_row in enumerate(parsed_grid):
        excel_row = header_row_idx + 1 + r_offset
        first_label = str(parsed_row[0][0] or "").strip() if parsed_row else ""
        second_label = str(parsed_row[1][0] or "").strip() if len(parsed_row) > 1 else ""
        is_summary = _is_summary_row(first_label) or _is_summary_row(second_label)
        ws.row_dimensions[excel_row].height = 22

        for c_idx, (value, num_format) in enumerate(parsed_row):
            col_num = c_idx + 1
            col_letter = get_column_letter(col_num)
            cell = ws.cell(row=excel_row, column=col_num)

            upgraded_formula = False
            if (
                auto_formulas
                and is_summary
                and isinstance(value, (int, float))
                and not _is_non_summable_header(headers[c_idx])
                and r_offset > segment_start_idx
            ):
                # Compute sum of preceding detail rows in this segment (excluding subtotals if grand total)
                is_grand = any(k in (first_label + second_label) for k in ("总计", "合计", "总投资")) and "小计" not in (first_label + second_label)
                candidate_rows = [
                    idx
                    for idx in range(segment_start_idx if not is_grand else 0, r_offset)
                    if isinstance(parsed_grid[idx][c_idx][0], (int, float))
                    and not _is_summary_row(str(parsed_grid[idx][0][0] or ""))
                    and not (len(parsed_grid[idx]) > 1 and _is_summary_row(str(parsed_grid[idx][1][0] or "")))
                ]
                if candidate_rows:
                    expected_sum = sum(float(parsed_grid[idx][c_idx][0]) for idx in candidate_rows)
                    if abs(expected_sum - float(value)) <= max(0.02, abs(float(value)) * 1e-4):
                        # Only write contiguous SUM range when rows are contiguous
                        if candidate_rows == list(range(candidate_rows[0], candidate_rows[-1] + 1)):
                            start_excel = header_row_idx + 1 + candidate_rows[0]
                            end_excel = header_row_idx + 1 + candidate_rows[-1]
                            cell.value = f"=SUM({col_letter}{start_excel}:{col_letter}{end_excel})"
                        else:
                            refs = ",".join(f"{col_letter}{header_row_idx + 1 + i}" for i in candidate_rows)
                            cell.value = f"=SUM({refs})"
                        upgraded_formula = True

            if not upgraded_formula:
                cell.value = value

            if num_format:
                cell.number_format = num_format
            cell.font = Font(name=font_name, size=10, bold=is_summary)
            if is_summary:
                cell.fill = _TOTAL_FILL
                cell.border = _TOTAL_BORDER
            else:
                if r_offset % 2 == 1:
                    cell.fill = _ZEBRA_FILL
                cell.border = _CELL_BORDER
            is_numeric = isinstance(value, (int, float))
            cell.alignment = Alignment(
                horizontal="right" if is_numeric else ("center" if col_num == 1 and len(str(value or "")) <= 6 else "left"),
                vertical="center",
                wrap_text=True,
            )

        if is_summary and "小计" in (first_label + second_label):
            segment_start_idx = r_offset + 1

    # Auto-fit column widths (CJK = 2 display units)
    for col_idx in range(1, col_count + 1):
        max_len = _display_len(headers[col_idx - 1])
        for raw_row in body_rows:
            max_len = max(max_len, _display_len(_strip_inline_markers(raw_row[col_idx - 1])))
        ws.column_dimensions[get_column_letter(col_idx)].width = max(10, min(46, max_len + 4))

    ws.freeze_panes = "A4"
    _configure_print(ws)


def _configure_print(ws: Any) -> None:
    ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0


def _strip_inline_markers(text: str) -> str:
    cleaned = re.sub(r"\*\*([^*]+?)\*\*", r"\1", text)
    cleaned = re.sub(r"`([^`]+?)`", r"\1", cleaned)
    return cleaned.strip()


def _parse_cell_value(text: str) -> tuple[Any, str | None]:
    stripped = text.strip()
    if not stripped:
        return "", None
    if _PERCENT_RE.fullmatch(stripped):
        num = float(stripped[:-1]) / 100.0
        return num, "0.00%"
    if _NUMBER_RE.fullmatch(stripped):
        raw = stripped.replace(",", "")
        if "." in raw:
            return float(raw), "#,##0.00"
        return int(raw), "#,##0"
    return stripped, None


def _is_summary_row(label: str) -> bool:
    normalized = re.sub(r"\s+", "", label)
    return any(normalized == kw or normalized.startswith(kw) for kw in _SUMMARY_ROW_KEYWORDS)


def _is_non_summable_header(header: str) -> bool:
    return any(hint in header for hint in _NON_SUM_HEADER_HINTS)


def _display_len(text: str) -> int:
    return sum(2 if ord(ch) > 127 else 1 for ch in text)


def _normalize_zip(payload: bytes) -> bytes:
    """Rewrite zip timestamps so identical Content always yields identical SHA-256."""

    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(payload), "r") as src, zipfile.ZipFile(out, "w") as dst:
        for info in sorted(src.infolist(), key=lambda item: item.filename):
            new_info = zipfile.ZipInfo(info.filename, date_time=(2026, 1, 1, 0, 0, 0))
            new_info.compress_type = zipfile.ZIP_DEFLATED
            new_info.external_attr = 0o600 << 16
            dst.writestr(new_info, src.read(info.filename))
    return out.getvalue()
