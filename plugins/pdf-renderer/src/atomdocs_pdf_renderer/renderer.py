"""Production PDF publication renderer built on DocxRenderer + WPS/LibreOffice + pypdf."""

from __future__ import annotations

from dataclasses import dataclass, replace
from importlib.metadata import PackageNotFoundError, distribution
import io
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any, Callable

from pypdf import PdfReader, PdfWriter, Transformation

from atomdocs import (
    PresentationError,
    RenderRequest,
    TargetDocument,
    TargetFormat,
    target_document,
)
from atomdocs_docx_renderer import DocxRenderer
from atomdocs_docx_renderer.regression_rendering import (
    LibreOfficePdfRenderer,
    WpsPdfRenderer,
)
from atomdocs_pdf_renderer.chrome_print import (
    find_chrome_executable,
    render_pdf_via_chrome,
)


TARGET_FORMAT = TargetFormat(
    id="pdf",
    mime_type="application/pdf",
    extension=".pdf",
    capabilities=frozenset(
        {
            "document",
            "heading",
            "paragraph",
            "code",
            "list",
            "table",
            "media",
            "reference-template",
            "native-style",
            "pdf",
        }
    ),
)

_PDF_ONLY_OPTIONS = frozenset(
    {
        "engine",
        "watermark",
        "watermark_opacity",
        "replace_pages",
        "append_pdfs",
    }
)


@dataclass(frozen=True, slots=True)
class PdfRenderer:
    """Compile Content via DocxRenderer and export a publication-grade PDF."""

    name: str = "pdf"
    base_version: str = "1.0.0a1"
    target_formats: frozenset[str] = frozenset({"pdf"})
    capabilities: frozenset[str] = TARGET_FORMAT.capabilities
    converter: Callable[[bytes, str], bytes] | None = None

    @property
    def version(self) -> str:
        """Include the active host PDF backend so incremental caches invalidate when WPS/LibreOffice is installed."""

        if self.converter is not None:
            return f"{self.base_version}+custom"
        if WpsPdfRenderer().available():
            return f"{self.base_version}+wps"
        if LibreOfficePdfRenderer(executable=os.environ.get("ATOMDOCS_SOFFICE") or None).available():
            return f"{self.base_version}+libreoffice"
        if find_chrome_executable() is not None:
            return f"{self.base_version}+chrome"
        return self.base_version

    def render(self, request: RenderRequest) -> TargetDocument:
        pdf_options, docx_options = _split_options(request.profile.options)
        engine = pdf_options["engine"]

        used_engine: str
        if self.converter is not None:
            docx_bytes = self._render_docx(request, docx_options)
            raw_pdf = self.converter(docx_bytes, engine)
            used_engine = engine
        else:
            raw_pdf, used_engine = self._render_with_engine(request, engine, docx_options)

        metadata = dict(request.publication_metadata)
        metadata.setdefault("creator", f"AtomDocs PDF Renderer ({used_engine})")
        final_pdf = compose_pdf(
            raw_pdf,
            project_root=request.project_root,
            watermark=pdf_options["watermark"],
            watermark_opacity=pdf_options["watermark_opacity"],
            replace_pages=pdf_options["replace_pages"],
            append_pdfs=pdf_options["append_pdfs"],
            metadata=metadata,
        )
        assert request.lowered is not None
        return target_document(
            "pdf",
            "pdf-1.7",
            final_pdf,
            request.lowered.fingerprint,
            request.publication_metadata,
        )

    def _render_docx(
        self,
        request: RenderRequest,
        docx_options: dict[str, Any],
    ) -> bytes:
        docx_profile = replace(
            request.profile,
            target_format=TargetFormat(
                "docx",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                ".docx",
                DocxRenderer.capabilities,
            ),
            options=docx_options,
        )
        docx_request = replace(request, profile=docx_profile)
        return DocxRenderer().render(docx_request).payload

    def _render_with_engine(
        self,
        request: RenderRequest,
        engine: str,
        docx_options: dict[str, Any],
    ) -> tuple[bytes, str]:
        wps = WpsPdfRenderer()
        lo_exec = os.environ.get("ATOMDOCS_SOFFICE") or None
        lo = LibreOfficePdfRenderer(executable=lo_exec)
        chrome = find_chrome_executable()

        if engine == "wps":
            if not wps.available():
                raise PresentationError(
                    "PDF renderer requires WPS CLI (wpscli word2pdf), which is unavailable on this host"
                )
            return _run_wps_pdf(wps, self._render_docx(request, docx_options)), "wps"
        if engine == "libreoffice":
            if not lo.available():
                raise PresentationError(
                    "PDF renderer requires LibreOffice (soffice or ATOMDOCS_SOFFICE), which is unavailable on this host"
                )
            return _run_libreoffice_pdf(lo, self._render_docx(request, docx_options)), "libreoffice"
        if engine == "chrome":
            if chrome is None:
                raise PresentationError(
                    "PDF renderer requires Google Chrome (ATOMDOCS_CHROME), which is unavailable on this host"
                )
            return render_pdf_via_chrome(request), "chrome-print"

        # Auto priority:
        # When embedded OpenType CFF fonts (e.g. builtin Noto Sans CJK SC .otf) are present,
        # prefer LibreOffice over WPS because WPS emits CFF streams under /CIDFontType2
        # (/FontFile2), which breaks strict PDF.js viewers (Chromium / Antigravity).
        has_embedded_fonts = bool(docx_options.get("embedded_fonts"))
        if has_embedded_fonts and lo.available() and request.profile.template is not None:
            return _run_libreoffice_pdf(lo, self._render_docx(request, docx_options)), "libreoffice"
        if wps.available() and request.profile.template is not None:
            return _run_wps_pdf(wps, self._render_docx(request, docx_options)), "wps"
        if lo.available() and request.profile.template is not None:
            return _run_libreoffice_pdf(lo, self._render_docx(request, docx_options)), "libreoffice"
        if chrome is not None:
            return render_pdf_via_chrome(request), "chrome-print"
        raise PresentationError(
            "No PDF conversion engine available. Install WPS Office (wpscli), LibreOffice "
            "(soffice / ATOMDOCS_SOFFICE), or Google Chrome (ATOMDOCS_CHROME)."
        )


def _split_options(raw: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    docx_allowed = {
        "east_asia_font",
        "embedded_fonts",
        "required_fonts",
        "update_fields",
        "refresh_indexes",
        "subset_embedded_fonts",
    }
    unknown = set(raw) - docx_allowed - _PDF_ONLY_OPTIONS
    if unknown:
        raise PresentationError(f"unknown PDF renderer options: {sorted(unknown)}")
    engine = raw.get("engine", "auto")
    if engine not in {"auto", "wps", "libreoffice", "chrome"}:
        raise PresentationError(
            "PDF renderer engine must be 'auto', 'wps', 'libreoffice', or 'chrome'"
        )
    watermark = raw.get("watermark", "")
    if not isinstance(watermark, str):
        raise PresentationError("PDF renderer watermark must be a string")
    opacity = raw.get("watermark_opacity", 0.16)
    if (
        isinstance(opacity, bool)
        or not isinstance(opacity, (int, float))
        or not 0.02 <= float(opacity) <= 0.8
    ):
        raise PresentationError(
            "PDF renderer watermark_opacity must be a number between 0.02 and 0.8"
        )
    replace_pages_raw = raw.get("replace_pages", {})
    if not isinstance(replace_pages_raw, dict):
        raise PresentationError("PDF renderer replace_pages requires a dictionary of page numbers to paths")
    replace_pages: dict[int, str] = {}
    for key, path_val in replace_pages_raw.items():
        try:
            page_no = int(key)
        except (TypeError, ValueError) as exc:
            raise PresentationError(
                f"PDF renderer replace_pages key must be a 1-based page integer: {key!r}"
            ) from exc
        if page_no < 1 or not isinstance(path_val, str) or not path_val.strip():
            raise PresentationError(
                f"invalid PDF replace_pages entry: {key!r} -> {path_val!r}"
            )
        replace_pages[page_no] = path_val.strip()

    append_raw = raw.get("append_pdfs", ())
    if (
        isinstance(append_raw, (str, bytes))
        or not isinstance(append_raw, (list, tuple))
        or any(not isinstance(item, str) or not item.strip() for item in append_raw)
    ):
        raise PresentationError("PDF renderer append_pdfs must be a list of file paths")

    pdf_opts = {
        "engine": engine,
        "watermark": watermark.strip(),
        "watermark_opacity": float(opacity),
        "replace_pages": replace_pages,
        "append_pdfs": tuple(item.strip() for item in append_raw),
    }
    docx_opts = {k: v for k, v in raw.items() if k in docx_allowed}
    return pdf_opts, docx_opts


def _convert_docx_bytes_to_pdf(docx_bytes: bytes, engine: str) -> bytes:
    """Convert DOCX bytes to PDF using WPS (preferred) or LibreOffice."""

    wps = WpsPdfRenderer()
    lo_exec = os.environ.get("ATOMDOCS_SOFFICE") or None
    lo = LibreOfficePdfRenderer(executable=lo_exec)

    if engine == "wps":
        if not wps.available():
            raise PresentationError(
                "PDF renderer requires WPS CLI (wpscli word2pdf), which is unavailable on this host"
            )
        return _run_wps_pdf(wps, docx_bytes)
    if engine == "libreoffice":
        if not lo.available():
            raise PresentationError(
                "PDF renderer requires LibreOffice (soffice or ATOMDOCS_SOFFICE), which is unavailable on this host"
            )
        return _run_libreoffice_pdf(lo, docx_bytes)

    if wps.available():
        return _run_wps_pdf(wps, docx_bytes)
    if lo.available():
        return _run_libreoffice_pdf(lo, docx_bytes)
    raise PresentationError(
        "No PDF conversion engine available. Install WPS Office (wpscli) or LibreOffice "
        "(set ATOMDOCS_SOFFICE if installed in a custom path)."
    )


def _run_wps_pdf(wps: WpsPdfRenderer, docx_bytes: bytes) -> bytes:
    work = Path(tempfile.mkdtemp(prefix="atomdocs-pdf-wps-", dir=wps.documents_dir))
    try:
        src = work / "input.docx"
        out = work / "output.pdf"
        src.write_bytes(docx_bytes)
        completed = subprocess.run(
            [
                str(wps.executable),
                "word2pdf",
                str(src),
                "-o",
                str(out),
                "--timeout",
                "120",
                "--json",
            ],
            capture_output=True,
            text=True,
            timeout=150,
            check=False,
        )
        if not out.is_file() or out.stat().st_size == 0:
            raise PresentationError(
                f"WPS PDF export failed ({completed.returncode}): "
                f"{completed.stderr.strip() or completed.stdout.strip()}"
            )
        return out.read_bytes()
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _run_libreoffice_pdf(lo: LibreOfficePdfRenderer, docx_bytes: bytes) -> bytes:
    assert lo.executable is not None
    with tempfile.TemporaryDirectory(prefix="atomdocs-pdf-lo-") as raw:
        work = Path(raw)
        profile = work / "profile"
        out_dir = work / "out"
        profile.mkdir()
        out_dir.mkdir()
        src = work / "input.docx"
        src.write_bytes(docx_bytes)
        completed = subprocess.run(
            [
                str(lo.executable),
                f"-env:UserInstallation={profile.as_uri()}",
                "--headless",
                "--convert-to",
                "pdf",
                "--outdir",
                str(out_dir),
                str(src),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        generated = out_dir / "input.pdf"
        if completed.returncode or not generated.is_file():
            raise PresentationError(
                f"LibreOffice PDF export failed ({completed.returncode}): "
                f"{completed.stderr.strip() or completed.stdout.strip()}"
            )
        return generated.read_bytes()


def compose_pdf(
    base_pdf: bytes,
    *,
    project_root: Path,
    watermark: str = "",
    watermark_opacity: float = 0.16,
    replace_pages: dict[int, str] | None = None,
    append_pdfs: tuple[str, ...] = (),
    metadata: dict[str, str] | None = None,
) -> bytes:
    """Post-process a PDF with page replacement, appendix merging, watermark, and metadata."""

    try:
        reader = PdfReader(io.BytesIO(base_pdf))
    except Exception as exc:
        raise PresentationError(f"invalid base PDF payload: {exc}") from exc
    if not reader.pages:
        raise PresentationError("rendered PDF has zero pages")

    replacements = replace_pages or {}
    replacement_readers: dict[int, PdfReader] = {}
    for page_no, rel_path in replacements.items():
        if page_no > len(reader.pages):
            raise PresentationError(
                f"PDF replace_pages targets page {page_no}, but document has only {len(reader.pages)} pages"
            )
        resolved = _safe_project_file(project_root, rel_path)
        rep_reader = PdfReader(str(resolved))
        if not rep_reader.pages:
            raise PresentationError(f"replacement PDF has zero pages: {rel_path}")
        replacement_readers[page_no] = rep_reader

    writer = PdfWriter()
    for idx, page in enumerate(reader.pages, start=1):
        if idx in replacement_readers:
            for rep_page in replacement_readers[idx].pages:
                writer.add_page(rep_page)
        else:
            writer.add_page(page)

    for rel_path in append_pdfs:
        resolved = _safe_project_file(project_root, rel_path)
        app_reader = PdfReader(str(resolved))
        for app_page in app_reader.pages:
            writer.add_page(app_page)

    if watermark:
        wm_cache: dict[tuple[int, int], PdfReader] = {}
        for page in writer.pages:
            w_pt = max(1, round(float(page.mediabox.width)))
            h_pt = max(1, round(float(page.mediabox.height)))
            key = (w_pt, h_pt)
            if key not in wm_cache:
                wm_bytes = _build_watermark_page_pdf(
                    watermark,
                    width_pt=w_pt,
                    height_pt=h_pt,
                    opacity=watermark_opacity,
                )
                wm_cache[key] = PdfReader(io.BytesIO(wm_bytes))
            wm_page = wm_cache[key].pages[0]
            page.merge_transformed_page(wm_page, Transformation(), over=True)

    meta_dict: dict[str, str] = {"/Producer": "AtomDocs PDF Renderer"}
    if metadata:
        if metadata.get("title"):
            meta_dict["/Title"] = metadata["title"]
        if metadata.get("creator"):
            meta_dict["/Author"] = metadata["creator"]
        if metadata.get("subject"):
            meta_dict["/Subject"] = metadata["subject"]
        if metadata.get("keywords"):
            meta_dict["/Keywords"] = metadata["keywords"]
    writer.add_metadata(meta_dict)

    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _safe_project_file(project_root: Path, relative_path: str) -> Path:
    root = project_root.resolve()
    target = (root / relative_path).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise PresentationError(
            f"PDF composition file escapes project root: {relative_path}"
        ) from exc
    if not target.is_file():
        raise PresentationError(f"PDF composition file not found: {relative_path}")
    return target


def _build_watermark_page_pdf(
    text: str,
    *,
    width_pt: int,
    height_pt: int,
    opacity: float,
) -> bytes:
    """Render a crisp diagonal Chinese/ASCII watermark page via Pillow into a 1-page PDF."""

    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise PresentationError("Pillow is required for PDF watermark rendering") from exc

    scale = 2
    img_w = width_pt * scale
    img_h = height_pt * scale
    canvas = Image.new("RGBA", (img_w, img_h), (255, 255, 255, 0))
    font = _load_watermark_font(size=max(36, min(72, img_w // 18)))

    # Draw tiled diagonal watermark on an oversized overlay then rotate
    diag = int((img_w**2 + img_h**2) ** 0.5)
    overlay = Image.new("RGBA", (diag, diag), (255, 255, 255, 0))
    draw = ImageDraw.Draw(overlay)
    alpha = max(10, min(200, round(opacity * 255)))
    fill = (140, 148, 160, alpha)

    bbox = draw.textbbox((0, 0), text, font=font)
    tw = max(120, bbox[2] - bbox[0])
    th = max(40, bbox[3] - bbox[1])
    step_x = tw + 180
    step_y = th + 220
    for y in range(0, diag, step_y):
        offset_x = (y // step_y % 2) * (step_x // 2)
        for x in range(-offset_x, diag, step_x):
            draw.text((x, y), text, font=font, fill=fill)

    rotated = overlay.rotate(32, resample=Image.Resampling.BICUBIC)
    left = (rotated.width - img_w) // 2
    top = (rotated.height - img_h) // 2
    cropped = rotated.crop((left, top, left + img_w, top + img_h))
    # Composite onto pure white then convert to RGB for universal PDF transparency via Multiply-free overlay
    # Note: to keep watermark transparent over page content without obscuring text, save RGBA alpha via PDF mask:
    # Pillow's PDF encoder flattens RGBA onto white; instead emit a clean vector-like translucent appearance
    # by constructing a tiny PDF XObject with /SMask when possible, or white-keyed light tint.
    return _rgba_image_to_transparent_pdf(cropped, width_pt=width_pt, height_pt=height_pt)


def _rgba_image_to_transparent_pdf(image: Any, *, width_pt: int, height_pt: int) -> bytes:
    """Wrap an RGBA Pillow image into a 1-page PDF with real /SMask alpha transparency."""

    import zlib

    rgba = image.convert("RGBA")
    rgb_bytes = rgba.convert("RGB").tobytes()
    alpha_bytes = rgba.getchannel("A").tobytes()
    rgb_z = zlib.compress(rgb_bytes, level=6)
    alpha_z = zlib.compress(alpha_bytes, level=6)
    w_px, h_px = rgba.size

    objects: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    # 1: Catalog, 2: Pages, 3: Page, 4: SMask, 5: Image XObject, 6: Content stream
    add_obj(b"<< /Type /Catalog /Pages 2 0 R >>")
    add_obj(b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>")
    add_obj(
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width_pt} {height_pt}] "
        f"/Resources << /XObject << /WM 5 0 R >> >> /Contents 6 0 R >>".encode("ascii")
    )
    add_obj(
        f"<< /Type /XObject /Subtype /Image /Width {w_px} /Height {h_px} "
        f"/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode "
        f"/Length {len(alpha_z)} >>\nstream\n".encode("ascii")
        + alpha_z
        + b"\nendstream"
    )
    add_obj(
        f"<< /Type /XObject /Subtype /Image /Width {w_px} /Height {h_px} "
        f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /SMask 4 0 R /Filter /FlateDecode "
        f"/Length {len(rgb_z)} >>\nstream\n".encode("ascii")
        + rgb_z
        + b"\nendstream"
    )
    content = f"q {width_pt} 0 0 {height_pt} 0 0 cm /WM Do Q".encode("ascii")
    add_obj(
        f"<< /Length {len(content)} >>\nstream\n".encode("ascii")
        + content
        + b"\nendstream"
    )

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for idx, obj in enumerate(objects, start=1):
        offsets.append(buf.tell())
        buf.write(f"{idx} 0 obj\n".encode("ascii"))
        buf.write(obj)
        buf.write(b"\nendobj\n")
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets:
        buf.write(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.write(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return buf.getvalue()


def _load_watermark_font(size: int) -> Any:
    from PIL import ImageFont

    try:
        builtin = distribution("mpl-font").locate_file(
            Path("mpl_font") / "fonts" / "noto" / "NotoSansCJKsc-Regular.otf"
        )
        if Path(builtin).is_file():
            return ImageFont.truetype(str(builtin), size=size)
    except (PackageNotFoundError, OSError):
        pass
    for fallback in (
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Light.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ):
        if Path(fallback).is_file():
            try:
                return ImageFont.truetype(fallback, size=size)
            except OSError:
                continue
    return ImageFont.load_default()
