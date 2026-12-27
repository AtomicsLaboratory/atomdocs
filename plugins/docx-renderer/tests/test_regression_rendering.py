from __future__ import annotations

from pathlib import Path

import pytest

from atomdocs_docx_renderer.regression_rendering import (
    LibreOfficePdfRenderer,
    RegressionRender,
    RegressionRenderingError,
    WpsPdfRenderer,
    compare_renders,
    qualification_environment,
    regression_renderers,
    select_regression_renderer,
    _wps_reported_success,
)


def _ppm(path: Path, pixels: bytes, *, width: int = 2, height: int = 1) -> Path:
    path.write_bytes(f"P6\n{width} {height}\n255\n".encode() + pixels)
    return path


def test_wps_renderer_has_highest_priority() -> None:
    renderers = regression_renderers()
    assert renderers[0].id == "wps-pdf"
    assert renderers[0].priority > renderers[1].priority


def test_libreoffice_renderer_prefers_installed_release() -> None:
    application = Path("/Applications/LibreOffice.app/Contents/MacOS/soffice")
    renderer = LibreOfficePdfRenderer()
    if application.is_file():
        assert renderer.executable == str(application)


def test_required_renderer_fails_without_silent_fallback(tmp_path: Path) -> None:
    renderer = WpsPdfRenderer(executable=tmp_path / "missing", documents_dir=tmp_path)
    assert not renderer.available()
    with pytest.raises(RegressionRenderingError, match="unknown regression renderer"):
        select_regression_renderer("missing")


def test_wps_success_event_accepts_post_conversion_process_crash() -> None:
    assert _wps_reported_success(
        [{"type": "completed", "status": "success", "output": "output.pdf"}]
    )
    assert not _wps_reported_success(
        [{"type": "completed", "status": "failed"}]
    )


def test_pixel_difference_counts_changed_pixels(tmp_path: Path) -> None:
    left = tmp_path / "left.ppm"
    right = tmp_path / "right.ppm"
    _ppm(left, b"\x00\x00\x00\xff\xff\xff")
    _ppm(right, b"\x00\x00\x00\xff\x00\xff")
    reference = RegressionRender("test", "1", tmp_path / "a.pdf", (left,), 144)
    candidate = RegressionRender("test", "1", tmp_path / "b.pdf", (right,), 144)
    difference = compare_renders(reference, candidate)
    assert difference.changed_pixels == 1
    assert not difference.exact


def test_pixel_difference_requires_same_page_count(tmp_path: Path) -> None:
    page = _ppm(tmp_path / "page.ppm", b"\x00\x00\x00\xff\xff\xff")
    reference = RegressionRender("test", "1", tmp_path / "a.pdf", (page,), 144)
    candidate = RegressionRender("test", "1", tmp_path / "b.pdf", (), 144)
    difference = compare_renders(reference, candidate)
    assert difference.changed_pixels == 2
    assert not difference.exact


def test_qualification_environment_fingerprint_covers_dpi_and_font_inventory() -> None:
    first, first_fingerprint = qualification_environment("test", "1", dpi=144)
    second, second_fingerprint = qualification_environment("test", "1", dpi=192)

    assert first["font_inventory_fingerprint"]
    assert first["field_policy"] == "render-current-field-result"
    assert first["comparison_color_format"] == "RGB"
    assert first_fingerprint.startswith("sha256:")
    assert first_fingerprint != second_fingerprint
