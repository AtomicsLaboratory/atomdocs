"""Normalize and validate generated output, evidence, and runtime metadata."""

from __future__ import annotations

from typing import Any

from atomdocs.errors import ContentError
from atomdocs.fingerprints import fingerprint_value
from atomdocs.generation_models import (
    EvidenceBinding,
    GenerationDeclaration,
    GenerationScope,
    GeneratorOutput,
    _ValidatedOutput,
)

def _validated_output(
    raw: GeneratorOutput | dict[str, Any] | str,
    declaration: GenerationDeclaration,
    scope: GenerationScope,
    block_id: str,
) -> _ValidatedOutput:
    output = _normalize_output(raw, block_id)
    evidence = _evidence_bindings(output.evidence, scope, block_id)
    if declaration.traceability == "required" and not evidence:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} requires "
            "Evidence Binding"
        )
    return _ValidatedOutput(value=output.value, evidence=evidence)


def _output_fingerprint(
    declaration: GenerationDeclaration,
    value: str,
) -> str:
    return fingerprint_value({"kind": declaration.output_kind, "value": value})


def _evidence_value(evidence: tuple[EvidenceBinding, ...]) -> list[dict[str, Any]]:
    return [
        {
            "output": item.output,
            "object": item.object_id,
            "fingerprint": item.object_fingerprint,
            "rationale": item.rationale,
            "field": item.field_id,
            "locator": item.source_locator,
        }
        for item in evidence
    ]

def _normalized_runtime_metadata(
    value: dict[str, Any] | None,
    kind: str,
    block_id: str,
) -> dict[str, Any] | None:
    if value is None:
        return None
    selected: dict[str, Any] = {}
    forbidden = (
        "authorization",
        "content",
        "credential",
        "prompt_text",
        "raw",
        "response_body",
        "secret",
    )
    for key, item in value.items():
        name = str(key).strip()
        normalized = name.casefold().replace("-", "_")
        if (
            not name
            or any(marker in normalized for marker in forbidden)
            or ("reasoning" in normalized and not normalized.endswith("_tokens"))
            or isinstance(item, (dict, list, tuple))
            or not (item is None or isinstance(item, (str, int, float, bool)))
        ):
            raise ContentError(
                f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} has "
                f"unsupported {kind} metadata: {name!r}"
            )
        selected[name] = item
    return selected


def _normalize_output(
    raw: GeneratorOutput | dict[str, Any] | str,
    block_id: str,
) -> GeneratorOutput:
    if isinstance(raw, str):
        value = raw
        evidence: tuple[dict[str, Any], ...] = ()
    elif isinstance(raw, GeneratorOutput):
        value = raw.value
        evidence = raw.evidence
    elif isinstance(raw, dict):
        value = raw.get("value")
        evidence_value = raw.get("evidence", ())
        if not isinstance(evidence_value, (list, tuple)) or not all(
            isinstance(item, dict) for item in evidence_value
        ):
            raise ContentError(
                f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} "
                "evidence must be a sequence of objects"
            )
        evidence = tuple(evidence_value)
    else:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} returned "
            f"unsupported output {type(raw).__name__}"
        )
    if not isinstance(value, str) or not value.strip():
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} "
            "must return non-empty rich text"
        )
    return GeneratorOutput(value=value, evidence=evidence)


def _evidence_bindings(
    raw: tuple[dict[str, Any], ...],
    scope: GenerationScope,
    block_id: str,
) -> tuple[EvidenceBinding, ...]:
    allowed = {item.id: item for item in scope.inputs}
    selected: list[EvidenceBinding] = []
    for item in raw:
        object_id = str(item.get("object_id", "")).strip()
        source = allowed.get(object_id)
        if source is None:
            raise ContentError(
                f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} "
                f"references evidence outside Scope: {object_id!r}"
            )
        output = str(item.get("output", "value")).strip()
        rationale = str(item.get("rationale", "")).strip()
        if not output or not rationale:
            raise ContentError(
                f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} "
                "Evidence Binding requires output and rationale"
            )
        selected.append(
            EvidenceBinding(
                output=output,
                object_id=object_id,
                object_fingerprint=source.fingerprint,
                rationale=rationale,
                field_id=(
                    str(item["field_id"]) if item.get("field_id") is not None else None
                ),
                source_locator=(
                    str(item["source_locator"])
                    if item.get("source_locator") is not None
                    else None
                ),
            )
        )
    return tuple(selected)
