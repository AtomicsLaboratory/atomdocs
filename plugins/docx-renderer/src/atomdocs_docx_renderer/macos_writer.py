"""Drive Writer's UNO API on its own main thread in a headless macOS process."""
from __future__ import annotations

import json
import os
import plistlib
from pathlib import Path
import subprocess

# Only this fixed application script is installed in the private job profile.
# Input URLs are passed as data, never interpolated into executable code.
_SCRIPT = """Option Explicit
Sub Refresh
    On Error GoTo Failed
    Dim doc As Object, indexes As Object, i As Long, pass As Integer
    Dim opts(3) As New com.sun.star.beans.PropertyValue
    Dim save(0) As New com.sun.star.beans.PropertyValue
    Dim file As Integer, pages As Long
    file = FreeFile
    Open Environ("ATOMDOCS_WRITER_LOG") For Output As #file
    opts(0).Name = "Hidden"
    opts(0).Value = True
    opts(1).Name = "MacroExecutionMode"
    opts(1).Value = com.sun.star.document.MacroExecMode.NEVER_EXECUTE
    opts(2).Name = "UpdateDocMode"
    opts(2).Value = com.sun.star.document.UpdateDocMode.NO_UPDATE
    opts(3).Name = "Silent"
    opts(3).Value = True
    doc = StarDesktop.loadComponentFromURL(Environ("ATOMDOCS_WRITER_INPUT"), "_blank", 0, opts())
    If Not doc.supportsService("com.sun.star.text.TextDocument") Then Error 5
    indexes = doc.getDocumentIndexes()
    For pass = 1 To 2
        For i = 0 To indexes.getCount() - 1
            indexes.getByIndex(i).update()
        Next i
        pages = doc.CurrentController.PageCount
        Print #file, "updated:" & CStr(indexes.getCount())
    Next pass
    save(0).Name = "FilterName"
    save(0).Value = "Office Open XML Text"
    doc.storeToURL(Environ("ATOMDOCS_WRITER_OUTPUT"), save())
    doc.close(True)
    Print #file, "pages:" & CStr(pages)
    Close #file
    Exit Sub
Failed:
    Print #file, "error:" & CStr(Err) & ":" & Error$
    Close #file
End Sub
"""


def refresh(job: Path, soffice: Path) -> None:
    profile = job / "profile"
    # Initialize first because Writer populates Standard on the first launch.
    standard = profile / "user/basic/Standard"
    subprocess.run([str(soffice), "-env:UserInstallation=" + profile.as_uri(),
                    "--headless", "--norestore", "--terminate_after_init"], check=True)
    standard.mkdir(parents=True, exist_ok=True)
    (standard / "script.xlb").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<library:library xmlns:library="http://openoffice.org/2000/library" '
        'library:name="Standard" library:passwordprotected="false">'
        '<library:element library:name="AtomDocs"/></library:library>'
    )
    (standard / "AtomDocs.xba").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<script:module xmlns:script="http://openoffice.org/2000/script" '
        'script:name="AtomDocs" script:language="StarBasic"><![CDATA['
        + _SCRIPT + ']]></script:module>'
    )
    log = job / "writer.log"
    env = dict(os.environ, ATOMDOCS_WRITER_LOG=str(log),
               ATOMDOCS_WRITER_INPUT=(job / "input.docx").as_uri(),
               ATOMDOCS_WRITER_OUTPUT=(job / "converted.docx").as_uri())
    subprocess.run([str(soffice), "-env:UserInstallation=" + profile.as_uri(),
                    "--headless", "--norestore", "--nodefault", "--nologo",
                    "macro:///Standard.AtomDocs.Refresh()"], env=env, check=True)
    receipt = _receipt(log.read_text(encoding="utf-8"))
    with (soffice.parent.parent / "Info.plist").open("rb") as stream:
        version = plistlib.load(stream)["CFBundleShortVersionString"]
    receipt["engine_version"] = {"ProductName": "LibreOffice", "ProductVersion": version}
    (job / "receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")


def _receipt(log: str) -> dict:
    lines = log.splitlines()
    if (len(lines) != 3 or lines[0] != lines[1] or not lines[0].startswith("updated:")
            or not lines[2].startswith("pages:")):
        raise RuntimeError("Writer did not confirm both index updates and export")
    count = int(lines[0].removeprefix("updated:"))
    pages = int(lines[2].removeprefix("pages:"))
    if count < 1 or pages < 1:
        raise RuntimeError("Writer reported no document indexes or pages")
    return {
        "page_count": pages,
        "commands": [
            {"commandName": "XDocumentIndex.update", "success": True, "index_count": count}
            for _ in range(2)
        ],
    }
