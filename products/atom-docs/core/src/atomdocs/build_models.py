"""Immutable results and ephemeral selections for AtomDocs builds."""

from __future__ import annotations

from dataclasses import dataclass

from atomdocs.analysis import StaticAnalysisResult
from atomdocs.content_models import Content, Template
from atomdocs.data_models import Object
from atomdocs.evidence import BuildEvidenceBundle
from atomdocs.generation import GenerationDeclaration, GenerationRequest
from atomdocs.incremental import IncrementalExecution
from atomdocs.policy import PolicyResult
from atomdocs.presentation import (
    Artifact,
    LoweredContent,
    TargetChannel,
    TargetDocument,
)
from atomdocs.project import LoadedProject
from atomdocs.quality import QualityReport


@dataclass(frozen=True, slots=True)
class DraftResult:
    id: str
    title: str
    title_translations: dict[str, str]
    folder: str
    order: int
    template: Template
    content: Content


@dataclass(frozen=True, slots=True)
class BuildResult:
    project: LoadedProject
    template: Template
    content: Content
    entry_draft: str
    drafts: dict[str, DraftResult]
    policy: PolicyResult
    analysis: StaticAnalysisResult
    quality: QualityReport
    channels: dict[str, TargetChannel]
    lowerings: dict[str, LoweredContent]
    targets: dict[str, TargetDocument]
    artifacts: dict[str, Artifact]
    selected_draft_id: str
    selected_channel_id: str | None
    selected_profile_ids: tuple[str, ...]
    incremental_executions: tuple[IncrementalExecution, ...] = ()
    bundle: BuildEvidenceBundle | None = None

    @property
    def objects(self) -> dict[str, Object]:
        return self.project.objects

    @property
    def instances(self) -> dict[str, Object]:
        """Compatibility view; new code should use ``objects``."""

        return self.objects


@dataclass(frozen=True, slots=True)
class BuildSelection:
    """Ephemeral selection for compiling one Draft to chosen outputs."""

    draft_id: str | None = None
    channel_id: str | None = None
    profile_ids: tuple[str, ...] = ()
    publication_metadata: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        keys = [key for key, _ in self.publication_metadata]
        if (
            any(
                not key.strip() or not value.strip()
                for key, value in self.publication_metadata
            )
            or len(set(keys)) != len(keys)
        ):
            raise ValueError(
                "Publication Metadata keys and values must be non-empty and keys unique"
            )


@dataclass(frozen=True, slots=True)
class PreparedGeneration:
    """One closed Model request prepared without invoking a Model Provider."""

    project: LoadedProject
    draft_id: str
    block_id: str
    declaration: GenerationDeclaration
    request: GenerationRequest
