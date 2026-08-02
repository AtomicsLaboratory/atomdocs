"""Project font assets installed into the current user's font library."""

from __future__ import annotations

import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from atomdocs.errors import PluginError
from atomdocs.fingerprints import fingerprint_bytes


FONT_SUFFIXES = {".otf", ".ttf", ".ttc"}


@dataclass(frozen=True, slots=True)
class InstalledFont:
    source: Path
    path: Path
    fingerprint: str


def install_fonts(font_files: tuple[Path, ...]) -> tuple[InstalledFont, ...]:
    if not font_files:
        return ()
    destination = _user_font_directory()
    destination.mkdir(parents=True, exist_ok=True)
    installed: list[InstalledFont] = []
    changed = False
    for source_value in font_files:
        source = Path(source_value).resolve()
        if not source.is_file() or source.suffix.casefold() not in FONT_SUFFIXES:
            raise PluginError(
                f"[QG-PRESENTATION-FONT] invalid Domain Plugin font asset: {source}"
            )
        fingerprint = fingerprint_bytes(source.read_bytes())
        target = destination / source.name
        if target.exists():
            existing = fingerprint_bytes(target.read_bytes())
            if existing != fingerprint:
                raise PluginError(
                    "[QG-PRESENTATION-FONT] installed font filename collision: "
                    f"{target}"
                )
        else:
            shutil.copy2(source, target)
            changed = True
        installed.append(InstalledFont(source, target, fingerprint))
    if changed:
        _refresh_font_cache(destination)
    return tuple(installed)


def _user_font_directory() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Fonts"
    if sys.platform.startswith("linux"):
        return Path.home() / ".local" / "share" / "fonts" / "atomdocs"
    raise PluginError(
        "[QG-PRESENTATION-FONT] automatic user font installation is not "
        f"implemented for platform {sys.platform!r}"
    )


def _refresh_font_cache(directory: Path) -> None:
    if not sys.platform.startswith("linux"):
        return
    command = shutil.which("fc-cache")
    if command is None:
        return
    completed = subprocess.run(
        [command, "-f", str(directory)],
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise PluginError(
            "[QG-PRESENTATION-FONT] cannot refresh the user font cache: "
            f"{completed.stderr.strip()}"
        )
