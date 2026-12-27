"""Read review markup retained in conventional Word parts without interpreting its history."""

from dataclasses import dataclass
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

__all__ = ["WordReviewMark", "read_docx_review_marks"]

_NAMESPACES = {
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
}
_STORIES = re.compile(r"word/(document|header[0-9]*|footer[0-9]*|footnotes|endnotes|comments)\.xml")
_MARKS = {
    "ins", "del", "moveFrom", "moveTo", "cellIns", "cellDel", "cellMerge",
    "pPrChange", "rPrChange", "sectPrChange", "tblPrChange", "tblPrExChange",
    "trPrChange", "tcPrChange", "tblGridChange", "numberingChange",
    "commentReference", "comment", "commentRangeStart", "commentRangeEnd",
}


@dataclass(frozen=True, slots=True)
class WordReviewMark:
    """A markup occurrence. Ordinals count only matching elements within this part."""

    part: str
    ordinal: int
    kind: str
    mark_id: str | None
    text: str | None


def read_docx_review_marks(
    path: Path | str, *, include_text: bool = False
) -> tuple[WordReviewMark, ...]:
    """List retained edits and comment occurrences in conventional WordprocessingML parts.

    No author metadata is returned. Text is opt-in and may contain sensitive material.
    A comment and its anchors are separate occurrences. A document can have no retained
    markup after revisions have been accepted or deleted. This cannot recover such edits.
    """
    marks: list[WordReviewMark] = []
    with ZipFile(path) as archive:
        parts = [item for item in archive.infolist() if _STORIES.fullmatch(item.filename)]
        if len(parts) != len({item.filename for item in parts}):
            raise ValueError("Duplicate Word document part")
        if not any(item.filename == "word/document.xml" for item in parts):
            raise ValueError("Missing word/document.xml")
        for part in sorted(parts, key=lambda x: x.filename):
            root = ET.fromstring(archive.read(part))
            ns, _, local = root.tag.removeprefix("{").partition("}")
            if ns not in _NAMESPACES or (
                part.filename == "word/document.xml" and local != "document"
            ):
                raise ValueError(f"Unsupported WordprocessingML part {part.filename}")
            prefix = "{" + ns + "}"
            text_tags = {prefix + name for name in ("t", "delText", "instrText", "delInstrText")}
            ordinal = 0
            for element in root.iter():
                if not element.tag.startswith(prefix):
                    continue
                kind = element.tag[len(prefix):]
                if kind not in _MARKS:
                    continue
                ordinal += 1
                text = None
                if include_text:
                    text = "".join(
                        node.text or "" for node in element.iter() if node.tag in text_tags
                    )
                marks.append(WordReviewMark(
                    part.filename, ordinal, kind, element.get(prefix + "id"), text
                ))
    return tuple(marks)
