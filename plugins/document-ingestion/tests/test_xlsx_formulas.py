from openpyxl import Workbook
from atomdocs_document_ingestion import read_xlsx_sheets


def test_formula_mode_preserves_coordinates_and_missing_cached_value(tmp_path):
    path = tmp_path / "formulas.xlsx"
    book = Workbook()
    sheet = book.active
    sheet.title = "工作量"
    sheet.append(["事项", "人天"])
    sheet.append(["开发", 10])
    sheet.cell(4, 2, "=SUM(B2:B3)")
    book.save(path)
    book.close()
    cached = read_xlsx_sheets(path)["工作量"]
    formulas = read_xlsx_sheets(path, data_only=False)["工作量"]
    assert cached == [["事项", "人天"], ["开发", 10], [None, None], [None, None]]
    assert formulas[3] == [None, "=SUM(B2:B3)"]
