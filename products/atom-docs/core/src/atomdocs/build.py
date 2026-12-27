"""The complete local Ingestion → Data → Content → Presentation pipeline."""

from atomdocs.build_generation import prepare_generation
from atomdocs.build_models import (
    BuildResult,
    BuildSelection,
    DraftResult,
    PreparedGeneration,
)
from atomdocs.build_pipeline import build, validate

__all__ = [
    "BuildResult",
    "BuildSelection",
    "DraftResult",
    "PreparedGeneration",
    "build",
    "prepare_generation",
    "validate",
]
