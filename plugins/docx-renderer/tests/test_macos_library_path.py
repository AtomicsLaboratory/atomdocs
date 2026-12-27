import pytest

from atomdocs_docx_renderer import libreoffice_worker


def test_kit_from_selected_macos_app(tmp_path, monkeypatch):
    monkeypatch.setattr(libreoffice_worker.sys, "platform", "darwin")
    binary = tmp_path / "Contents" / "MacOS" / "soffice"
    frameworks = binary.parent.parent / "Frameworks"
    frameworks.mkdir(parents=True)
    classic = frameworks / "libsofficeapp.dylib"
    merged = frameworks / "libmergedlo.dylib"
    classic.write_bytes(b"stub")
    with pytest.raises(RuntimeError, match="LibreOfficeKit"):
        libreoffice_worker._library_path(binary)
    merged.write_bytes(bytes(2048))
    assert libreoffice_worker._library_path(binary) == merged
    classic.write_bytes(bytes(2048))
    assert libreoffice_worker._library_path(binary) == classic
