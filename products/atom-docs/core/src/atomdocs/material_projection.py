"""Format-independent contract and dispatch for source-derived Materials."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping

from atomdocs.contracts_content import ContentSpec, MaterialSpec
from atomdocs.errors import IngestionError
from atomdocs.ingestion import Dataset, Source


@dataclass(frozen=True, slots=True)
class MaterialProjectionRequest:
    project_root: Path
    material_id: str
    specification: MaterialSpec
    source: Source


MaterialProjector = Callable[[MaterialProjectionRequest], None]


def project_materials(
    project_root: Path,
    content: ContentSpec,
    datasets: Mapping[str, Dataset],
    projectors: Mapping[str, MaterialProjector],
) -> None:
    """Invoke explicitly bound plugins before loading their Content materials."""
    for material_id, spec in content.materials.items():
        if spec.projection is None:
            continue
        projector = projectors.get(spec.projection)
        if projector is None:
            raise IngestionError(
                f"[QG-INGESTION-MATERIAL] {material_id}: "
                f"unknown material projector {spec.projection!r}"
            )
        try:
            source = datasets[spec.dataset].source(spec.source)
            projector(MaterialProjectionRequest(project_root, material_id, spec, source))
        except Exception as exc:
            raise IngestionError(
                f"[QG-INGESTION-MATERIAL] {material_id}: {exc}"
            ) from exc
