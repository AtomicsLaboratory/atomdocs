from datetime import datetime
from types import SimpleNamespace

import xlrd

from atomdocs_document_ingestion import read_xls_sheets


def test_xls_preserves_blank_rows_boolean_errors_and_epoch(monkeypatch):
    cells = [
        [(xlrd.XL_CELL_TEXT, "项目"), (xlrd.XL_CELL_NUMBER, 42)],
        [(xlrd.XL_CELL_EMPTY, ""), (xlrd.XL_CELL_BLANK, "")],
        [(xlrd.XL_CELL_BOOLEAN, 1), (xlrd.XL_CELL_ERROR, 7)],
        [(xlrd.XL_CELL_DATE, 0), (xlrd.XL_CELL_TEXT, "尾行")],
    ]
    sheet = SimpleNamespace(name="数据", nrows=4, ncols=2,
        cell=lambda row, column: SimpleNamespace(ctype=cells[row][column][0], value=cells[row][column][1]))

    class Book:
        datemode = 1
        closed = False

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.closed = True

        def sheets(self):
            return [sheet]

    book = Book()
    monkeypatch.setattr(xlrd, "open_workbook", lambda path, on_demand: book)
    rows = read_xls_sheets("example.xls")["数据"]
    assert rows == [["项目", 42], [None, None], [True, "#DIV/0!"], [datetime(1904, 1, 1), "尾行"]]
    assert book.closed
