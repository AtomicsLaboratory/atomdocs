from pathlib import Path

import pytest

from atomdocs.errors import PluginError
from atomdocs.fonts import install_fonts


def test_install_fonts_copies_assets_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source" / "Example.otf"
    source.parent.mkdir()
    source.write_bytes(b"font-content")
    destination = tmp_path / "fonts"
    refreshed: list[Path] = []
    monkeypatch.setattr(
        "atomdocs.fonts._user_font_directory",
        lambda: destination,
    )
    monkeypatch.setattr(
        "atomdocs.fonts._refresh_font_cache",
        refreshed.append,
    )

    first = install_fonts((source,))
    second = install_fonts((source,))

    assert first[0].path == destination / source.name
    assert first[0].fingerprint == second[0].fingerprint
    assert first[0].path.read_bytes() == b"font-content"
    assert refreshed == [destination]


def test_install_fonts_blocks_filename_collision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source" / "Example.otf"
    source.parent.mkdir()
    source.write_bytes(b"new-font")
    destination = tmp_path / "fonts"
    destination.mkdir()
    (destination / source.name).write_bytes(b"different-font")
    monkeypatch.setattr(
        "atomdocs.fonts._user_font_directory",
        lambda: destination,
    )

    with pytest.raises(
        PluginError,
        match="QG-PRESENTATION-FONT.*filename collision",
    ):
        install_fonts((source,))
