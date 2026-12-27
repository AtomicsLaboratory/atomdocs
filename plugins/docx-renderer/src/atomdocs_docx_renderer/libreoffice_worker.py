"""Process-isolated client of LibreOfficeKit's published C ABI.

ABI: https://github.com/LibreOffice/core/blob/master/include/LibreOfficeKit/LibreOfficeKit.h
Only document loading, index dispatch, serialization and lifecycle APIs are used.
"""
from __future__ import annotations

import ctypes as C
import json
import os
from pathlib import Path
import sys
import threading
import traceback

P, S, I = C.c_void_p, C.c_char_p, C.c_int
CALLBACK = C.CFUNCTYPE(None, I, S, P)
_OFFICE_MEMBERS = (
    "destroy", "documentLoad", "getError", "documentLoadWithOptions", "freeError",
    "registerCallback", "getFilterTypes", "setOptionalFeatures", "setDocumentPassword",
    "getVersionInfo",
)
_DOCUMENT_MEMBERS = (
    "destroy", "saveAs", "getDocumentType", "getParts", "getPartPageRectangles",
    "getPart", "setPart", "getPartName", "setPartMode", "paintTile", "getTileMode",
    "getDocumentSize", "initializeForRendering", "registerCallback", "postKeyEvent",
    "postMouseEvent", "postUnoCommand",
)


class _Interface:
    def __init__(self, pointer: int, members: tuple[str, ...]):
        if not pointer:
            raise RuntimeError("LibreOfficeKit returned an empty interface")
        self.pointer, self.members = pointer, members
        self.table = C.cast(pointer, C.POINTER(P))[0]
        self.size = C.c_size_t.from_address(self.table).value

    def call(self, name, result, signature=(), arguments=()):
        offset = C.sizeof(C.c_size_t) + self.members.index(name) * C.sizeof(P)
        if offset + C.sizeof(P) > self.size:
            raise RuntimeError(f"LibreOfficeKit ABI does not provide {name}")
        function = P.from_address(self.table + offset).value
        if not function:
            raise RuntimeError(f"LibreOfficeKit method is unavailable: {name}")
        return C.CFUNCTYPE(result, P, *signature)(function)(self.pointer, *arguments)

    def take_string(self, method: str) -> str:
        pointer = self.call(method, P)
        if not pointer:
            raise RuntimeError(f"LibreOfficeKit returned no {method}")
        try:
            return C.string_at(pointer).decode("utf-8")
        finally:
            # freeError has no pThis parameter in the public C ABI.
            offset = C.sizeof(C.c_size_t) + self.members.index("freeError") * C.sizeof(P)
            C.CFUNCTYPE(None, P)(P.from_address(self.table + offset).value)(pointer)


def _library_path(soffice: Path) -> Path:
    if sys.platform == "darwin":
        frameworks = soffice.parent.parent / "Frameworks"
        candidates = [frameworks / "libsofficeapp.dylib", frameworks / "libmergedlo.dylib"]
    else:
        candidates = [soffice.parent / "libsofficeapp.so", soffice.parent / "libmergedlo.so"]
    for path in candidates:
        if path.is_file() and path.stat().st_size > 1000:
            return path
    raise RuntimeError("configured LibreOffice does not provide LibreOfficeKit")


def _refresh(job: Path) -> None:
    request = json.loads((job / "request.json").read_text(encoding="utf-8"))
    soffice = Path(request["soffice"])
    if sys.platform == "darwin":
        from .macos_writer import refresh
        return refresh(job, soffice)
    library = C.CDLL(str(_library_path(soffice)))
    initialize = library.libreofficekit_hook_2
    initialize.argtypes, initialize.restype = [S, S], P
    office = _Interface(initialize(os.fsencode(soffice.parent), (job / "profile").as_uri().encode()), _OFFICE_MEMBERS)
    document = None
    try:
        version = json.loads(office.take_string("getVersionInfo"))
        pointer = office.call("documentLoadWithOptions", P, (S, S), (
            (job / "input.docx").as_uri().encode(), b"EnableMacrosExecution=false,Batch=true",
        ))
        if not pointer:
            raise RuntimeError("LibreOffice document load failed: " + office.take_string("getError"))
        document = _Interface(pointer, _DOCUMENT_MEMBERS)
        if document.call("getDocumentType", I) != 0:
            raise RuntimeError("index refresh requires a Writer document")
        document.call("initializeForRendering", None, (S,), (b"{}",))
        finished = threading.Event()
        receipts = []

        @CALLBACK
        def callback(kind, payload, _):
            if kind != 16 or not payload:  # LOK_CALLBACK_UNO_COMMAND_RESULT
                return
            try:
                message = json.loads(payload)
            except (ValueError, UnicodeDecodeError):
                return
            if message.get("commandName") == ".uno:UpdateAllIndexes":
                receipts.append(message)
                finished.set()

        document.call("registerCallback", None, (CALLBACK, P), (callback, None))
        # A second pass computes page references after the new index reflows.
        for _ in range(2):
            finished.clear()
            document.call("postUnoCommand", None, (S, S, C.c_bool), (b".uno:UpdateAllIndexes", None, True))
            if not finished.wait(30):
                raise RuntimeError("index update completion was not reported")
            if receipts[-1].get("success") is not True:
                raise RuntimeError("LibreOffice rejected the index update")
        pages = document.call("getParts", I)
        saved = document.call("saveAs", I, (S, S, S), ((job / "converted.docx").as_uri().encode(), b"docx", None))
        if saved != 1:
            raise RuntimeError("LibreOffice save failed: " + office.take_string("getError"))
        (job / "receipt.json").write_text(json.dumps({
            "engine_version": version, "page_count": pages, "commands": receipts,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    finally:
        if document is not None:
            document.call("destroy", None)
        office.call("destroy", None)


def main(arguments: list[str] | None = None) -> int:
    args = sys.argv[1:] if arguments is None else arguments
    if len(args) != 1:
        raise ValueError("index worker requires one job directory")
    status = 0
    try:
        _refresh(Path(args[0]).resolve())
    except Exception:
        traceback.print_exc()
        status = 1
    sys.stdout.flush()
    sys.stderr.flush()
    # The worker has disposed both LOK interfaces. Terminate the disposable
    # process without running C++ static destructors after LOK's own shutdown;
    # those destructors can access an already-disposed clipboard singleton.
    os._exit(status)


if __name__ == "__main__":
    main()
