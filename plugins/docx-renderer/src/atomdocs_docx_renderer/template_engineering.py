"""Transactional file API for engineering a normalized DOCX template."""

from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from atomdocs_docx_renderer.regression_rendering import (
    RegressionRender,
    RegressionRenderer,
    RegressionRenderingError,
    compare_renders,
    select_regression_renderer,
)
from atomdocs_docx_renderer.template_normalization import (
    NORMALIZATION_RULESET_VERSION,
    NormalizedTemplate,
    TemplateNormalizationError,
    normalize_docx,
)


@dataclass(frozen=True, slots=True)
class EngineeredTemplate:
    root: Path
    template: Path
    reference: Path
    content: Path
    styles: Path
    bindings: Path
    inspection: Path
    qualification: Path
    normalized: NormalizedTemplate
    renderer: str
    renderer_version: str
    dpi: int
    changed_pixels: int
    environment_fingerprint: str


def engineer_template(
    source: Path,
    output: Path,
    *,
    renderer_id: str | None = None,
    dpi: int = 144,
    replace: bool = False,
) -> EngineeredTemplate:
    """Normalize one DOCX and publish assets only after exact renderer qualification."""

    source = source.resolve()
    output = output.resolve()
    if not source.is_file():
        raise TemplateNormalizationError(f"DOCX source does not exist: {source}")
    if source.suffix.lower() != ".docx":
        raise TemplateNormalizationError(f"template source must be a DOCX: {source}")
    if output == source or source.is_relative_to(output):
        raise TemplateNormalizationError(
            "template output must not replace or contain the source DOCX"
        )
    if dpi <= 0:
        raise TemplateNormalizationError("regression DPI must be positive")
    if output.exists() and not replace:
        raise TemplateNormalizationError(
            f"template output already exists (pass replace=True to replace it): {output}"
        )

    output.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".atomdocs-template-", dir=output.parent))
    try:
        payload = source.read_bytes()
        normalized = normalize_docx(payload)
        paths = _write_assets(stage, payload, normalized)
        renderer = select_regression_renderer(renderer_id)
        regression_root = stage / ".regression"
        reference_render, reference_attempts = _stable_render(
            renderer,
            paths["reference"],
            regression_root,
            label="reference",
            dpi=dpi,
        )
        candidate_render, candidate_attempts = _stable_render(
            renderer,
            paths["template"],
            regression_root,
            label="candidate",
            dpi=dpi,
        )
        if (
            candidate_render.environment_fingerprint
            != reference_render.environment_fingerprint
        ):
            raise RegressionRenderingError(
                "qualification environment changed between reference and candidate renders"
            )
        difference = compare_renders(reference_render, candidate_render)
        qualification = {
            "schema_version": "1",
            "kind": "exact-rendering-qualification",
            "normalizer": {
                "id": "docx",
                "version": NORMALIZATION_RULESET_VERSION,
            },
            "status": "qualified" if difference.exact else "failed",
            "renderer": {
                "id": renderer.id,
                "version": reference_render.backend_version,
                "priority": renderer.priority,
                "stabilization_attempts": {
                    "reference": reference_attempts,
                    "candidate": candidate_attempts,
                },
            },
            "dpi": dpi,
            "environment": reference_render.environment,
            "environment_fingerprint": reference_render.environment_fingerprint,
            "reference_pages": difference.reference_pages,
            "candidate_pages": difference.candidate_pages,
            "changed_pixels": difference.changed_pixels,
            "exact": difference.exact,
            "source_fingerprint": normalized.source_fingerprint,
            "normalized_fingerprint": normalized.normalized_fingerprint,
        }
        paths["qualification"].write_text(
            json.dumps(qualification, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        shutil.rmtree(regression_root)
        if not difference.exact:
            raise TemplateNormalizationError(
                "normalized template failed exact rendering qualification: "
                f"{difference.changed_pixels} changed pixels across "
                f"{difference.reference_pages}/{difference.candidate_pages} pages"
            )
        if output.exists():
            if output.is_dir():
                shutil.rmtree(output)
            else:
                output.unlink()
        stage.replace(output)
        stage = output
        published = {name: output / path.name for name, path in paths.items()}
        return EngineeredTemplate(
            root=output,
            template=published["template"],
            reference=published["reference"],
            content=published["content"],
            styles=published["styles"],
            bindings=published["bindings"],
            inspection=published["inspection"],
            qualification=published["qualification"],
            normalized=normalized,
            renderer=renderer.id,
            renderer_version=reference_render.backend_version,
            dpi=dpi,
            changed_pixels=difference.changed_pixels,
            environment_fingerprint=reference_render.environment_fingerprint,
        )
    except (OSError, RegressionRenderingError) as exc:
        raise TemplateNormalizationError(str(exc)) from exc
    finally:
        if stage.exists() and stage != output:
            shutil.rmtree(stage)


def _stable_render(
    renderer: RegressionRenderer,
    source: Path,
    root: Path,
    *,
    label: str,
    dpi: int,
    required_consecutive: int = 3,
    maximum_attempts: int = 8,
) -> tuple[RegressionRender, int]:
    """Reject sporadic backend layout states before comparing two assets."""

    previous: RegressionRender | None = None
    consecutive = 1
    for attempt in range(1, maximum_attempts + 1):
        current = renderer.render(source, root / f"{label}-{attempt}", dpi=dpi)
        if previous is not None:
            consecutive = (
                consecutive + 1
                if compare_renders(previous, current).exact
                else 1
            )
        if consecutive >= required_consecutive:
            return current, attempt
        previous = current
    raise RegressionRenderingError(
        f"{renderer.id} did not produce {required_consecutive} consecutive "
        f"identical {label} renders "
        f"within {maximum_attempts} attempts"
    )


def _write_assets(
    root: Path,
    source: bytes,
    normalized: NormalizedTemplate,
) -> dict[str, Path]:
    paths = {
        "template": root / "template.docx",
        "reference": root / "reference.docx",
        "content": root / "content.md",
        "styles": root / "styles.yaml",
        "bindings": root / "bindings.yaml",
        "inspection": root / "inspection.json",
        "qualification": root / "qualification.json",
    }
    paths["template"].write_bytes(normalized.docx)
    paths["reference"].write_bytes(source)
    paths["content"].write_bytes(normalized.content_md)
    paths["styles"].write_bytes(normalized.styles_yaml)
    paths["bindings"].write_bytes(normalized.bindings_yaml)
    paths["inspection"].write_bytes(normalized.inspection_json)
    return paths
