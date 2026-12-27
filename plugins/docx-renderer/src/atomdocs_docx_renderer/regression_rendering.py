"""DOCX regression renderers and strict raster comparison."""

from __future__ import annotations

import json
import hashlib
import locale
import os
import plistlib
import platform
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


class RegressionRenderingError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class RegressionRender:
    backend: str
    backend_version: str
    pdf: Path
    pages: tuple[Path, ...]
    dpi: int
    environment: dict[str, str | int] = field(default_factory=dict)
    environment_fingerprint: str = ""


@dataclass(frozen=True, slots=True)
class PixelDifference:
    reference_pages: int
    candidate_pages: int
    changed_pixels: int

    @property
    def exact(self) -> bool:
        return self.reference_pages == self.candidate_pages and self.changed_pixels == 0


class RegressionRenderer(Protocol):
    id: str
    priority: int

    def available(self) -> bool: ...

    def render(self, source: Path, output_dir: Path, *, dpi: int = 144) -> RegressionRender: ...


def qualification_environment(
    renderer_id: str,
    renderer_version: str,
    *,
    dpi: int,
) -> tuple[dict[str, str | int], str]:
    """Freeze every external input that can change qualification pixels."""

    environment: dict[str, str | int] = {
        "renderer": renderer_id,
        "renderer_version": renderer_version,
        "rasterizer": "pdftoppm",
        "rasterizer_version": _command_version("pdftoppm", "-v"),
        "dpi": dpi,
        "pixel_format": "ppm-rgb8",
        "comparison_color_format": "RGB",
        "locale": locale.setlocale(locale.LC_ALL, None),
        "language": os.environ.get("LANG", ""),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "field_policy": "render-current-field-result",
        "font_inventory_fingerprint": _font_inventory_fingerprint(),
    }
    payload = json.dumps(
        environment,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return environment, f"sha256:{hashlib.sha256(payload).hexdigest()}"


class WpsPdfRenderer:
    """Render with the WPS layout engine through its supported CLI."""

    id = "wps-pdf"
    priority = 1000

    def __init__(
        self,
        executable: Path = Path("/Applications/wpsoffice.app/Contents/MacOS/wpscli"),
        documents_dir: Path | None = None,
    ) -> None:
        self.executable = executable
        self.documents_dir = documents_dir or Path.home() / "Documents"

    def available(self) -> bool:
        return self.executable.is_file() and self.documents_dir.is_dir()

    def render(self, source: Path, output_dir: Path, *, dpi: int = 144) -> RegressionRender:
        source = source.resolve()
        if not source.is_file():
            raise RegressionRenderingError(f"DOCX source does not exist: {source}")
        if not self.available():
            raise RegressionRenderingError("WPS CLI or writable Documents directory is unavailable")
        output_dir.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix="atomdocs-wps-render-", dir=self.documents_dir))
        try:
            staged = work / "input.docx"
            staged_pdf = work / "output.pdf"
            shutil.copyfile(source, staged)
            completed = subprocess.run(
                [
                    str(self.executable),
                    "word2pdf",
                    str(staged),
                    "-o",
                    str(staged_pdf),
                    "--timeout",
                    "120",
                    "--json",
                ],
                capture_output=True,
                text=True,
                timeout=150,
                check=False,
            )
            events = _json_lines(completed.stdout)
            succeeded = staged_pdf.is_file() and (
                completed.returncode == 0 or _wps_reported_success(events)
            )
            if not succeeded:
                detail = events[-1] if events else completed.stderr.strip() or completed.stdout.strip()
                raise RegressionRenderingError(
                    f"WPS PDF rendering failed ({completed.returncode}): {detail}"
                )
            pdf = output_dir / "document.pdf"
            shutil.copyfile(staged_pdf, pdf)
        finally:
            shutil.rmtree(work)
        pages = _rasterize(pdf, output_dir, dpi=dpi)
        version = self.version()
        environment, environment_fingerprint = qualification_environment(
            self.id,
            version,
            dpi=dpi,
        )
        return RegressionRender(
            self.id,
            version,
            pdf,
            pages,
            dpi,
            environment,
            environment_fingerprint,
        )

    def version(self) -> str:
        info = self.executable.parents[1] / "Info.plist"
        if not info.is_file():
            return "unknown"
        with info.open("rb") as stream:
            document = plistlib.load(stream)
        return str(document.get("CFBundleShortVersionString") or document.get("CFBundleVersion") or "unknown")


class LibreOfficePdfRenderer:
    id = "libreoffice-pdf"
    priority = 100

    def __init__(self, executable: str | None = None) -> None:
        self.executable = executable or _libreoffice_executable()

    def available(self) -> bool:
        return self.executable is not None

    def render(self, source: Path, output_dir: Path, *, dpi: int = 144) -> RegressionRender:
        if not self.available():
            raise RegressionRenderingError("LibreOffice is unavailable")
        output_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="atomdocs-lo-render-") as raw:
            work = Path(raw)
            profile = work / "profile"
            converted = work / "converted"
            staged = work / "input.docx"
            profile.mkdir()
            converted.mkdir()
            # LibreOffice 26.2 produces different pagination/raster output for
            # byte-identical DOCX packages named reference.docx and
            # template.docx.  A fixed staging basename removes that hidden
            # document-identity input from regression rendering.
            shutil.copyfile(source.resolve(), staged)
            completed = subprocess.run(
                [
                    str(self.executable),
                    f"-env:UserInstallation={profile.as_uri()}",
                    "--headless",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(converted),
                    str(staged),
                ],
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            generated = converted / "input.pdf"
            if completed.returncode or not generated.is_file():
                raise RegressionRenderingError(
                    f"LibreOffice PDF rendering failed ({completed.returncode}): "
                    f"{completed.stderr.strip() or completed.stdout.strip()}"
                )
            pdf = output_dir / "document.pdf"
            shutil.copyfile(generated, pdf)
        pages = _rasterize(pdf, output_dir, dpi=dpi)
        version = self.version()
        environment, environment_fingerprint = qualification_environment(
            self.id,
            version,
            dpi=dpi,
        )
        return RegressionRender(
            self.id,
            version,
            pdf,
            pages,
            dpi,
            environment,
            environment_fingerprint,
        )

    def version(self) -> str:
        if self.executable is None:
            return "unavailable"
        completed = subprocess.run(
            [self.executable, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return completed.stdout.strip() or "unknown"


def regression_renderers() -> tuple[RegressionRenderer, ...]:
    return tuple(sorted((WpsPdfRenderer(), LibreOfficePdfRenderer()), key=lambda item: -item.priority))


def _libreoffice_executable() -> str | None:
    """Prefer the installed release over workspace/runtime shims.

    Codex's document runtime exposes a LibreOfficeDev build on PATH.  Layout is
    version-sensitive, so silently selecting that alpha build changed this
    template from eight pages to seven.  The application bundle is the user's
    stable rendering engine and therefore wins when present.
    """

    application = Path("/Applications/LibreOffice.app/Contents/MacOS/soffice")
    if application.is_file():
        return str(application)
    return shutil.which("soffice") or shutil.which("libreoffice")


def select_regression_renderer(required: str | None = None) -> RegressionRenderer:
    renderers = regression_renderers()
    if required is not None:
        selected = next((item for item in renderers if item.id == required), None)
        if selected is None:
            raise RegressionRenderingError(f"unknown regression renderer: {required}")
        if not selected.available():
            raise RegressionRenderingError(f"required regression renderer is unavailable: {required}")
        return selected
    selected = next((item for item in renderers if item.available()), None)
    if selected is None:
        raise RegressionRenderingError("no DOCX regression renderer is available")
    return selected


def compare_renders(reference: RegressionRender, candidate: RegressionRender) -> PixelDifference:
    changed = 0
    shared = min(len(reference.pages), len(candidate.pages))
    for index in range(shared):
        left_width, left_height, left = _read_ppm(reference.pages[index])
        right_width, right_height, right = _read_ppm(candidate.pages[index])
        if (left_width, left_height) != (right_width, right_height):
            changed += max(left_width * left_height, right_width * right_height)
            continue
        changed += sum(
            left[offset : offset + 3] != right[offset : offset + 3]
            for offset in range(0, len(left), 3)
        )
    for page in (*reference.pages[shared:], *candidate.pages[shared:]):
        width, height, _ = _read_ppm(page)
        changed += width * height
    return PixelDifference(len(reference.pages), len(candidate.pages), changed)


def _rasterize(pdf: Path, output_dir: Path, *, dpi: int) -> tuple[Path, ...]:
    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm is None:
        raise RegressionRenderingError("pdftoppm is unavailable")
    prefix = output_dir / "page"
    completed = subprocess.run(
        [pdftoppm, "-r", str(dpi), str(pdf), str(prefix)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    pages = tuple(sorted(output_dir.glob("page-*.ppm"), key=_page_number))
    if completed.returncode or not pages:
        raise RegressionRenderingError(
            f"PDF rasterization failed ({completed.returncode}): {completed.stderr.strip()}"
        )
    return pages


def _page_number(path: Path) -> int:
    return int(path.stem.rsplit("-", 1)[1])


def _command_version(command: str, argument: str) -> str:
    executable = shutil.which(command)
    if executable is None:
        return "unavailable"
    completed = subprocess.run(
        [executable, argument],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return (completed.stdout or completed.stderr).strip().splitlines()[0]


def _font_inventory_fingerprint() -> str:
    """Fingerprint the font resolver input without publishing local file paths."""

    fc_list = shutil.which("fc-list")
    if fc_list is None:
        return "unavailable"
    completed = subprocess.run(
        [fc_list, "--format", "%{family}\t%{style}\t%{file}\n"],
        capture_output=True,
        timeout=30,
        check=False,
    )
    if completed.returncode:
        return "unavailable"
    rows = sorted(set(completed.stdout.splitlines()))
    return f"sha256:{hashlib.sha256(b'\n'.join(rows)).hexdigest()}"


def _read_ppm(path: Path) -> tuple[int, int, bytes]:
    payload = path.read_bytes()
    if not payload.startswith(b"P6\n"):
        raise RegressionRenderingError(f"unsupported raster format: {path}")
    header, pixels = payload.split(b"\n255\n", 1)
    tokens = [token for line in header.splitlines()[1:] if not line.startswith(b"#") for token in line.split()]
    if len(tokens) != 2:
        raise RegressionRenderingError(f"invalid PPM header: {path}")
    width, height = (int(token) for token in tokens)
    if len(pixels) != width * height * 3:
        raise RegressionRenderingError(f"invalid PPM payload: {path}")
    return width, height, pixels


def _json_lines(value: str) -> list[object]:
    result: list[object] = []
    for line in value.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            result.append(json.loads(line))
        except json.JSONDecodeError:
            result.append(line)
    return result


def _wps_reported_success(events: list[object]) -> bool:
    return any(
        isinstance(event, dict)
        and event.get("type") == "completed"
        and event.get("status") == "success"
        for event in events
    )
