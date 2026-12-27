"""Generated Segment sidecar registry: generation state tracked outside Markdown."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from atomdocs.errors import ContentError

SCHEMA_VERSION = "1"
SEGMENT_STATES = ("draft", "reviewing", "accepted", "rejected")


def generation_registry_path(source_path: Path) -> Path:
    """Return the canonical sidecar path for Markdown or Block Tree source."""

    name = source_path.name
    for suffix in (".blocks.yaml", ".blocks.yml"):
        if name.casefold().endswith(suffix):
            return source_path.with_name(
                name[: -len(suffix)] + ".generated.yaml"
            )
    return source_path.with_suffix(".generated.yaml")


def load_generation_registry(path: Path) -> dict[str, Any]:
    """Load a `<doc>.generated.yaml` registry; a missing file yields an empty one."""
    if not path.is_file():
        return {"schema_version": SCHEMA_VERSION, "segments": {}}
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] cannot read Generated Segment "
            f"registry {path.name}: {exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Segment registry {path.name} "
            "must be an object"
        )
    segments = payload.get("segments")
    if not isinstance(segments, dict):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Segment registry {path.name} "
            "must define segments"
        )
    for segment_id, entry in segments.items():
        _validate_registry_entry(str(segment_id), entry)
    return payload


def save_generation_registry(path: Path, registry: dict[str, Any]) -> None:
    """Atomically write the registry."""
    segments = registry.get("segments")
    if not isinstance(segments, dict):
        raise ContentError(
            "[QG-CONTENT-GENERATION] registry must define segments"
        )
    kept: dict[str, Any] = {}
    for segment_id, entry in segments.items():
        if isinstance(entry, dict):
            _validate_registry_entry(str(segment_id), entry)
            kept[str(segment_id)] = entry
    payload = {
        "schema_version": SCHEMA_VERSION,
        "segments": kept,
    }
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    temporary.replace(path)


def _validate_registry_entry(segment_id: str, entry: Any) -> None:
    if not isinstance(entry, dict):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] segment {segment_id!r} must be an object"
        )
    state = str(entry.get("state", "draft"))
    if state not in SEGMENT_STATES:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] segment {segment_id!r} has unsupported "
            f"state {state!r}"
        )
    if not str(entry.get("generator", "")).strip():
        raise ContentError(
            f"[QG-CONTENT-GENERATION] segment {segment_id!r} requires a generator"
        )
    if not str(entry.get("instruction", "")).strip():
        raise ContentError(
            f"[QG-CONTENT-GENERATION] segment {segment_id!r} requires an instruction"
        )
