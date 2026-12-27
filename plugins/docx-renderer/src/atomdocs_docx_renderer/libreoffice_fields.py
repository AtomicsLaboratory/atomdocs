"""Bounded index refresh through LibreOfficeKit or headless Writer."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import zipfile
from lxml import etree as E

from atomdocs import PresentationError
from .font_preservation import restore_embedded_fonts

WORKER_FLAG = "--atomdocs-docx-index-worker"


@dataclass(frozen=True, slots=True)
class IndexRefreshResult:
    output: Path
    job_directory: Path
    source_fingerprint: str
    output_fingerprint: str
    engine_version: dict[str, str]
    page_count: int
    commands: tuple[dict[str, object], ...]


def worker_command(job: Path) -> list[str]:
    prefix = ([sys.executable, WORKER_FLAG] if getattr(sys, "frozen", False)
              else [sys.executable, "-m", "atomdocs_docx_renderer.libreoffice_worker"])
    return [*prefix, str(job)]


def _fingerprint(payload: bytes) -> str:
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _validate_package(path: Path) -> None:
    try:
        with zipfile.ZipFile(path) as archive:
            if "word/document.xml" not in archive.namelist():
                raise PresentationError("index refresh requires a Word document package")
            if archive.testzip() is not None:
                raise PresentationError("index refresh encountered a corrupt DOCX part")
    except zipfile.BadZipFile as exc:
        raise PresentationError("index refresh requires a valid DOCX package") from exc


def refresh_docx_indexes(
    source: Path, output: Path, *, soffice: Path,
    working_directory: Path, timeout_seconds: float = 60,
) -> IndexRefreshResult:
    """Write a new DOCX with Writer-generated index entries and page numbers.

    LibreOffice reserializes the document; callers qualify that layout against
    their publication requirements. Embedded font parts are preserved. The
    isolated job retains the exact input, raw conversion, logs and receipt.
    """
    source, output = source.resolve(), output.resolve()
    job, soffice = working_directory.resolve(), soffice.resolve()
    if source == output or output.exists():
        raise PresentationError("index refresh requires a new output path")
    if not source.is_file() or source.suffix.lower() != ".docx":
        raise PresentationError("index refresh requires an existing DOCX source")
    if output.suffix.lower() != ".docx":
        raise PresentationError("index refresh output must be DOCX")
    if not soffice.is_file() or not os.access(soffice, os.X_OK):
        raise PresentationError("index refresh requires an executable LibreOffice converter")
    if isinstance(timeout_seconds, bool) or not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 300:
        raise PresentationError("index refresh timeout must be within 0–300 seconds")
    if os.name != "posix":
        raise PresentationError("isolated index refresh currently supports POSIX hosts")
    try:
        job.mkdir(mode=0o700, parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise PresentationError("index refresh requires a new job directory") from exc
    # Compile against one immutable input snapshot, even if the source changes
    # while the external layout engine is running.
    source_payload = source.read_bytes()
    staged = job / "input.docx"
    staged.write_bytes(source_payload)
    _validate_package(staged)
    (job / "request.json").write_text(json.dumps({"soffice": str(soffice)}), encoding="utf-8")
    with (job / "stdout.log").open("wb") as stdout, (job / "stderr.log").open("wb") as stderr:
        process = subprocess.Popen(
            worker_command(job), stdout=stdout, stderr=stderr,
            env={**os.environ, "SAL_USE_VCLPLUGIN": "svp"}, start_new_session=True,
        )
        try:
            returncode = process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            _stop(process)
            raise PresentationError(f"LibreOffice index refresh timed out; logs: {job}") from exc
        except BaseException:
            _stop(process)
            raise
    receipt = job / "receipt.json"
    if returncode or not receipt.is_file():
        raise PresentationError(f"LibreOffice index refresh failed (exit {returncode}); logs: {job}")
    try:
        result = json.loads(receipt.read_text(encoding="utf-8"))
        commands = result["commands"]
        expected = "XDocumentIndex.update" if sys.platform == "darwin" else ".uno:UpdateAllIndexes"
        if len(commands) != 2 or any(
            item.get("commandName") != expected or item.get("success") is not True
            for item in commands
        ):
            raise ValueError("index update did not report success")
        pages = result["page_count"]
        if type(pages) is not int or pages < 1 or not isinstance(result["engine_version"], dict):
            raise ValueError("invalid engine receipt")
        raw = job / "converted.docx"
        _validate_package(raw)
        payload = restore_embedded_fonts(source_payload, raw.read_bytes())
        payload = _publication_package(source_payload, payload)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        raise PresentationError(f"invalid index refresh result; logs: {job}") from exc
    output.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation also protects a destination created while Writer ran.
    with output.open("xb") as stream:
        stream.write(payload)
    completed = IndexRefreshResult(
        output, job, _fingerprint(source_payload), _fingerprint(payload),
        result["engine_version"], pages, tuple(commands),
    )
    (job / "publication.json").write_text(json.dumps({
        "source_fingerprint": completed.source_fingerprint,
        "output_fingerprint": completed.output_fingerprint,
        "output": str(output), "engine_version": completed.engine_version,
        "page_count_at_refresh": pages,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return completed


def _publication_package(original: bytes, converted: bytes) -> bytes:
    """Keep publication metadata and stabilize engine-generated TOC identities."""
    output = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(original)) as source, zipfile.ZipFile(io.BytesIO(converted)) as target:
        namespace = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        parser = E.XMLParser(resolve_entities=False)
        old_document = E.fromstring(source.read("word/document.xml"), parser)
        new_document = E.fromstring(target.read("word/document.xml"), parser)
        original_names = {node.get(namespace + "name") for node in old_document.iter(namespace + "bookmarkStart")}
        occupied = {node.get(namespace + "name") for node in new_document.iter(namespace + "bookmarkStart")}
        identity = hashlib.sha256(original).hexdigest()[:12]
        renamed = {}
        for index, node in enumerate(new_document.iter(namespace + "bookmarkStart")):
            name = node.get(namespace + "name", "")
            if name not in original_names and re.fullmatch(r"__RefHeading___Toc\d+_\d+", name):
                replacement = f"_AtomDocsTOC_{identity}_{index:06d}"
                while replacement in occupied:
                    replacement += "_"
                occupied.add(replacement)
                renamed[name] = replacement
        pattern = re.compile(r"(?<![A-Za-z0-9_])(?:" + "|".join(map(re.escape, renamed)) + r")(?![A-Za-z0-9_])") if renamed else None
        with zipfile.ZipFile(output, "w") as archive:
            archive.comment = target.comment
            for existing in target.infolist():
                part = existing.filename
                payload = (source.read(part) if part == "docProps/core.xml" and part in source.namelist()
                           else target.read(part))
                if renamed and part.startswith("word/") and part.endswith(".xml"):
                    document = E.fromstring(payload, parser)
                    changed = False
                    for node in document.iter():
                        for attribute in (namespace + "name", namespace + "anchor"):
                            value = node.get(attribute)
                            if value in renamed:
                                node.set(attribute, renamed[value])
                                changed = True
                        if node.tag == namespace + "instrText" and node.text:
                            value = pattern.sub(lambda match: renamed[match.group()], node.text)
                            if value != node.text:
                                node.text, changed = value, True
                    if changed:
                        payload = E.tostring(document, encoding="utf-8", xml_declaration=True)
                info = zipfile.ZipInfo(part, (1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(info, payload)
    return output.getvalue()


def _stop(process: subprocess.Popen) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
