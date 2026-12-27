"""Format-neutral public API and plugin boundary for style normalization."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import Protocol

from atomdocs.errors import PluginError, StyleNormalizationError


@dataclass(frozen=True, slots=True)
class StyleNormalizationRequest:
    source: Path
    output: Path
    qualification_backend: str | None = None
    dpi: int = 144
    replace: bool = False


@dataclass(frozen=True, slots=True)
class StyleInspectionRequest:
    source: Path


@dataclass(frozen=True, slots=True)
class StyleInspectionResult:
    schema_version: str
    normalizer: str
    normalizer_version: str
    source: Path
    source_fingerprint: str
    graph_fingerprint: str
    package_parts: tuple[str, ...]
    element_count: int
    free_style_element_count: int
    coverage: dict[str, object]
    style_domain_fingerprint: str
    diagnostics: tuple[dict[str, object], ...] = ()


@dataclass(frozen=True, slots=True)
class StyleVerificationRequest:
    reference: Path
    candidate: Path
    qualification_backend: str | None = None
    dpi: int = 144


@dataclass(frozen=True, slots=True)
class StyleVerificationResult:
    schema_version: str
    normalizer: str
    normalizer_version: str
    reference: Path
    candidate: Path
    qualification_backend: str
    qualification_backend_version: str
    dpi: int
    reference_pages: int
    candidate_pages: int
    changed_pixels: int
    exact: bool
    environment_fingerprint: str


@dataclass(frozen=True, slots=True)
class StyleNormalizationResult:
    schema_version: str
    normalizer: str
    normalizer_version: str
    source: Path
    output: Path
    assets: tuple[tuple[str, Path], ...]
    asset_fingerprints: tuple[tuple[str, str], ...]
    qualification_backend: str
    qualification_backend_version: str
    dpi: int
    changed_pixels: int
    element_count: int
    registered_style_count: int
    physical_recipe_count: int
    free_style_element_count: int
    environment_fingerprint: str
    style_domain_fingerprint: str


class StyleNormalizer(Protocol):
    id: str
    version: str
    source_extensions: frozenset[str]

    def inspect(self, request: StyleInspectionRequest) -> StyleInspectionResult: ...

    def normalize(self, request: StyleNormalizationRequest) -> StyleNormalizationResult: ...

    def verify(self, request: StyleVerificationRequest) -> StyleVerificationResult: ...


def inspect_styles(
    source: Path,
    *,
    normalizer_id: str | None = None,
) -> StyleInspectionResult:
    request = StyleInspectionRequest(source=source.resolve())
    normalizer = load_style_normalizer(request.source, required=normalizer_id)
    return _validated_result(normalizer, _invoke(normalizer, "inspect", request))


def normalize_styles(
    source: Path,
    output: Path,
    *,
    normalizer_id: str | None = None,
    qualification_backend: str | None = None,
    dpi: int = 144,
    replace: bool = False,
) -> StyleNormalizationResult:
    request = StyleNormalizationRequest(
        source=source.resolve(),
        output=output.resolve(),
        qualification_backend=qualification_backend,
        dpi=dpi,
        replace=replace,
    )
    normalizer = load_style_normalizer(request.source, required=normalizer_id)
    return _validated_result(normalizer, _invoke(normalizer, "normalize", request))


def verify_style_normalization(
    reference: Path,
    candidate: Path,
    *,
    normalizer_id: str | None = None,
    qualification_backend: str | None = None,
    dpi: int = 144,
) -> StyleVerificationResult:
    request = StyleVerificationRequest(
        reference=reference.resolve(),
        candidate=candidate.resolve(),
        qualification_backend=qualification_backend,
        dpi=dpi,
    )
    normalizer = load_style_normalizer(request.reference, required=normalizer_id)
    return _validated_result(normalizer, _invoke(normalizer, "verify", request))


def load_style_normalizer(source: Path, *, required: str | None = None) -> StyleNormalizer:
    candidates: list[StyleNormalizer] = []
    for point in entry_points(group="atomdocs.style_normalizers"):
        if required is not None and point.name != required:
            continue
        candidate = point.load()
        normalizer = candidate() if isinstance(candidate, type) else candidate
        missing = [
            name
            for name in (
                "id",
                "version",
                "source_extensions",
                "inspect",
                "normalize",
                "verify",
            )
            if not hasattr(normalizer, name)
        ]
        if missing:
            raise PluginError(
                f"style normalizer {point.name!r} is missing contract attributes: {missing}"
            )
        candidates.append(normalizer)
    if required is not None:
        if len(candidates) != 1:
            raise PluginError(
                f"expected one atomdocs.style_normalizers entry point named {required!r}, "
                f"got {len(candidates)}"
            )
        return candidates[0]
    matches = [
        candidate
        for candidate in candidates
        if source.suffix.casefold() in candidate.source_extensions
    ]
    if len(matches) != 1:
        raise PluginError(
            "expected one style normalizer for "
            f"{source.suffix.casefold() or '<no extension>'!r}, got {len(matches)}"
        )
    return matches[0]


def _invoke(normalizer: StyleNormalizer, method: str, request: object):
    try:
        return getattr(normalizer, method)(request)
    except StyleNormalizationError:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        subject = getattr(request, "source", getattr(request, "reference", None))
        raise StyleNormalizationError(str(exc), subject=str(subject)) from exc


def _validated_result(normalizer: StyleNormalizer, result):
    if (
        result.normalizer != normalizer.id
        or result.normalizer_version != normalizer.version
    ):
        raise StyleNormalizationError(
            "style normalizer result identity or version does not match "
            "the selected plugin"
        )
    return result
