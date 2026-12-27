"""Resolve project-local media references into immutable Resources."""

from __future__ import annotations

import mimetypes
from pathlib import Path

from atomdocs.content_models import Resource
from atomdocs.errors import ContentError
from atomdocs.fingerprints import fingerprint_bytes


def _resolve_resource(resource_id: str, reference: str, project_root: Path) -> Resource:
    path = (project_root / reference).resolve()
    try:
        path.relative_to(project_root)
    except ValueError as exc:
        raise ContentError(
            f"[QG-CONTENT-RESOURCE] Resource escapes project: {reference}"
        ) from exc
    if not path.is_file():
        raise ContentError(f"[QG-CONTENT-RESOURCE] Resource not found: {path}")
    media_type = (
        "image/x-emf"
        if path.suffix.casefold() == ".emf"
        else mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    )
    if not media_type.startswith("image/"):
        raise ContentError(
            f"[QG-CONTENT-RESOURCE] initial Media Block requires an image: {path}"
        )
    try:
        payload = path.read_bytes()
    except OSError as exc:
        raise ContentError(f"[QG-CONTENT-RESOURCE] cannot read Resource {path}: {exc}") from exc
    return Resource(
        id=resource_id,
        media_type=media_type,
        path=path,
        fingerprint=fingerprint_bytes(payload),
        source=reference,
    )
