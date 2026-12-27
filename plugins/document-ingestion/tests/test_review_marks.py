"""Retained review markup in WordprocessingML."""
from xml.etree.ElementTree import ParseError
from zipfile import ZipFile

import pytest

from atomdocs_document_ingestion.review_marks import read_docx_review_marks

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
STRICT = "http://purl.oclc.org/ooxml/wordprocessingml/main"


def specimen(path, main, *, ns=W, extras=None):
    with ZipFile(path, "w") as package:
        package.writestr(
            "word/document.xml",
            f'<w:document xmlns:w="{ns}"><w:body>{main}</w:body></w:document>',
        )
        for name, xml in (extras or {}).items():
            package.writestr(name, xml)
    return path


@pytest.mark.parametrize("ns", [W, STRICT])
def test_changes_and_comment_anchors(tmp_path, ns):
    path = specimen(
        tmp_path / "review.docx",
        '<w:p><w:commentRangeStart w:id="2"/>'
        '<w:del w:id="1" w:author="Author"><w:r><w:delText>49</w:delText></w:r></w:del>'
        '<w:ins w:id="7"><w:r><w:t>5</w:t><w:t>0</w:t></w:r></w:ins>'
        '<w:commentRangeEnd w:id="2"/><w:r><w:commentReference w:id="2"/></w:r></w:p>',
        ns=ns,
        extras={
            "word/comments.xml": (
                f'<w:comments xmlns:w="{ns}"><w:comment w:id="2" w:author="Author">'
                '<w:p><w:r><w:t>check</w:t></w:r></w:p></w:comment></w:comments>'
            ),
            "word/footer2.xml": f'<w:ftr xmlns:w="{ns}"><w:rPrChange/></w:ftr>',
        },
    )
    safe = read_docx_review_marks(path)
    assert all(mark.text is None for mark in safe)
    assert "Author" not in repr(safe)
    marks = read_docx_review_marks(str(path), include_text=True)
    assert [(m.kind, m.ordinal, m.text) for m in marks] == [
        ("comment", 1, "check"), ("commentRangeStart", 1, ""),
        ("del", 2, "49"), ("ins", 3, "50"), ("commentRangeEnd", 4, ""),
        ("commentReference", 5, ""), ("rPrChange", 1, ""),
    ]
    assert marks[0].mark_id == marks[5].mark_id == "2"
    assert marks[-1].part == "word/footer2.xml"


def test_settings_and_unrelated_xml_are_not_edits(tmp_path):
    path = specimen(
        tmp_path / "empty.docx",
        '<w:p><w:r><w:t>insert</w:t></w:r></w:p><other:ins xmlns:other="urn:other"/>',
        extras={
            "word/settings.xml": f'<w:settings xmlns:w="{W}"><w:trackRevisions/></w:settings>',
            "customXml/document.xml": f'<w:ins xmlns:w="{W}"/>',
        },
    )
    assert read_docx_review_marks(path) == ()


def test_incomplete_or_invalid_package_is_not_a_clean_read(tmp_path):
    path = tmp_path / "bad.docx"
    with ZipFile(path, "w"):
        pass
    with pytest.raises(ValueError, match="Missing"):
        read_docx_review_marks(path)
    with pytest.raises(ParseError):
        read_docx_review_marks(specimen(path, "<broken>"))
    with pytest.raises(ValueError, match="Unsupported"):
        read_docx_review_marks(specimen(path, "", ns="urn:test"))
