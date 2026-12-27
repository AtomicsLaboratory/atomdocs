from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import sys
import zipfile

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from lxml import etree as E
import pytest

from atomdocs import PresentationError
from atomdocs_docx_renderer import libreoffice_fields as fields
from atomdocs_docx_renderer.font_preservation import restore_embedded_fonts
from atomdocs_docx_renderer.fonts import embed_fonts, resolve_embedded_fonts

W = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


def _source(path: Path) -> Path:
    doc = Document()
    p = doc.add_paragraph()
    for kind in ("begin", "separate", "end"):
        r = OxmlElement("w:r")
        field = OxmlElement("w:fldChar")
        field.set(qn("w:fldCharType"), kind)
        r.append(field)
        p._p.append(r)
        if kind == "begin":
            r = OxmlElement("w:r")
            instruction = OxmlElement("w:instrText")
            instruction.text = ' TOC \\o "1-2" \\h \\z '
            r.append(instruction)
            p._p.append(r)
        if kind == "separate":
            p.add_run("Stale chapter 99")
    doc.add_page_break()
    doc.add_heading("Current alpha", level=1)
    doc.add_paragraph("First chapter body survives the format roundtrip.")
    doc.add_page_break()
    doc.add_heading("Current beta", level=1)
    doc.add_paragraph("Second chapter body survives the format roundtrip.")
    doc.save(path)
    return path


def test_existing_destination_is_preserved(tmp_path: Path):
    source = _source(tmp_path / "source.docx")
    with pytest.raises(PresentationError, match="new output"):
        fields.refresh_docx_indexes(source, source, soffice=Path(sys.executable), working_directory=tmp_path / "job")
    assert not (tmp_path / "job").exists()


def test_worker_exit_zero_without_receipt_is_not_success(tmp_path: Path, monkeypatch):
    source = _source(tmp_path / "source.docx")
    monkeypatch.setattr(fields, "worker_command", lambda job: [sys.executable, "-c", "pass"])
    with pytest.raises(PresentationError, match="index refresh failed"):
        fields.refresh_docx_indexes(source, tmp_path / "result.docx", soffice=Path(sys.executable), working_directory=tmp_path / "job")
    assert not (tmp_path / "result.docx").exists()


def test_timeout_stops_the_owned_worker(tmp_path: Path, monkeypatch):
    source = _source(tmp_path / "source.docx")
    monkeypatch.setattr(fields, "worker_command", lambda job: [sys.executable, "-c", "import time; time.sleep(60)"])
    processes = []
    original = fields.subprocess.Popen
    def track(*args, **kwargs):
        p = original(*args, **kwargs)
        processes.append(p)
        return p
    monkeypatch.setattr(fields.subprocess, "Popen", track)
    with pytest.raises(PresentationError, match="timed out"):
        fields.refresh_docx_indexes(source, tmp_path / "result.docx", soffice=Path(sys.executable), working_directory=tmp_path / "job", timeout_seconds=0.2)
    assert processes[0].poll() is not None
    assert not (tmp_path / "result.docx").exists()


def test_worker_protocol_supports_standalone_host(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert fields.worker_command(tmp_path) == [sys.executable, fields.WORKER_FLAG, str(tmp_path)]


def test_preserved_font_payloads_and_keys_survive_conversion(tmp_path: Path):
    plain = _source(tmp_path / "source.docx").read_bytes()
    fonts = resolve_embedded_fonts([{"family": "Noto Sans CJK SC", "style": "regular", "source": "builtin:noto-sans-cjk-sc-regular"}], tmp_path)
    with zipfile.ZipFile(io.BytesIO(plain)) as z:
        update = embed_fonts(z.read("word/fontTable.xml"), None, z.read("[Content_Types].xml"), fonts, set(z.namelist()))
        parts = {info.filename: z.read(info.filename) for info in z.infolist()}
    parts.update(update.parts)
    parts.update({"word/fontTable.xml": update.font_table, "word/_rels/fontTable.xml.rels": update.relationships, "[Content_Types].xml": update.content_types})
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for name, data in parts.items():
            z.writestr(name, data)
    restored = restore_embedded_fonts(buffer.getvalue(), plain)
    with zipfile.ZipFile(io.BytesIO(restored)) as z:
        assert z.read("word/document.xml") == parts["word/document.xml"]
        embedded = [z.read(n) for n in z.namelist() if n.startswith("word/fonts/")]
        assert embedded == list(update.parts.values())
        table = E.fromstring(z.read("word/fontTable.xml"))
        assert table.xpath("//w:embedRegular/@w:fontKey", namespaces=W) == ["{" + str(fonts[0].font_key).upper() + "}"]
        assert z.testzip() is None


@pytest.mark.skipif(not os.environ.get("ATOMDOCS_TEST_SOFFICE"), reason="requires explicitly selected LibreOffice runtime")
def test_real_engine_rebuilds_toc_links_and_page_numbers(tmp_path: Path):
    tmp_path = tmp_path / "目录刷新 #1"
    tmp_path.mkdir()
    source = _source(tmp_path / "source.docx")
    before = source.read_bytes()
    result = fields.refresh_docx_indexes(source, tmp_path / "result.docx", soffice=Path(os.environ["ATOMDOCS_TEST_SOFFICE"]), working_directory=tmp_path / "job")
    assert source.read_bytes() == before
    assert (tmp_path / "job/input.docx").read_bytes() == before
    assert result.source_fingerprint == "sha256:" + hashlib.sha256(before).hexdigest()
    with zipfile.ZipFile(result.output) as z:
        xml = E.fromstring(z.read("word/document.xml"))
        toc = xml.xpath("//w:sdt//w:p", namespaces=W)
        assert ["".join(p.xpath(".//w:t/text()", namespaces=W)) for p in toc] == ["Current alpha2", "Current beta3"]
        text = "".join(xml.xpath("//w:t/text()", namespaces=W))
        assert "Stale chapter" not in text
        assert "First chapter body survives" in text
        assert "Second chapter body survives" in text
        anchors = set(xml.xpath("//w:sdt//w:hyperlink/@w:anchor", namespaces=W))
        bookmarks = set(xml.xpath("//w:bookmarkStart/@w:name", namespaces=W))
        assert len(anchors) == 2
        assert anchors <= bookmarks
        with zipfile.ZipFile(source) as original:
            assert z.read("docProps/core.xml") == original.read("docProps/core.xml")
    assert result.page_count == 3
    if sys.platform == "darwin":
        assert [item["index_count"] for item in result.commands] == [1, 1]
    assert (tmp_path / "job/publication.json").is_file()
    repeated = fields.refresh_docx_indexes(source, tmp_path / "repeat.docx", soffice=Path(os.environ["ATOMDOCS_TEST_SOFFICE"]), working_directory=tmp_path / "repeat-job")
    assert repeated.output_fingerprint == result.output_fingerprint


@pytest.mark.parametrize("log", [
    "updated:1\npages:3",
    "updated:1\nupdated:1\nerror:5",
    "updated:0\nupdated:0\npages:3",
    "updated:2\nupdated:1\npages:3",
    "updated:1\nupdated:1\npages:0",
])
def test_writer_rejects_unconfirmed_refresh(log: str):
    from atomdocs_docx_renderer.macos_writer import _receipt

    with pytest.raises(RuntimeError):
        _receipt(log)
