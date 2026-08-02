"""Controlled Content generation with closed input scopes and evidence bindings."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Literal

from atomdocs.errors import ContentError
from atomdocs.fingerprints import fingerprint_value


Traceability = Literal["optional", "required"]
ReviewPolicy = Literal["none", "required"]


@dataclass(frozen=True, slots=True)
class GenerationInput:
    id: str
    kind: str
    value: Any
    fingerprint: str
    source_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class GenerationScope:
    slot_ids: tuple[str, ...]
    block_ids: tuple[str, ...] = ()
    resource_ids: tuple[str, ...] = ()
    diagnostic_ids: tuple[str, ...] = ()
    inputs: tuple[GenerationInput, ...] = ()
    fingerprint: str = ""

    @classmethod
    def create(
        cls,
        *,
        slot_ids: tuple[str, ...],
        block_ids: tuple[str, ...] = (),
        resource_ids: tuple[str, ...] = (),
        diagnostic_ids: tuple[str, ...] = (),
        inputs: tuple[GenerationInput, ...] = (),
    ) -> "GenerationScope":
        value = {
            "slots": slot_ids,
            "blocks": block_ids,
            "resources": resource_ids,
            "diagnostics": diagnostic_ids,
            "inputs": [
                {
                    "id": item.id,
                    "kind": item.kind,
                    "fingerprint": item.fingerprint,
                    "sources": item.source_ids,
                }
                for item in inputs
            ],
        }
        return cls(
            slot_ids,
            block_ids,
            resource_ids,
            diagnostic_ids,
            inputs,
            fingerprint_value(value),
        )


@dataclass(frozen=True, slots=True)
class GenerationDeclaration:
    generator_id: str
    instruction: str
    scope_slots: tuple[str, ...]
    scope_blocks: tuple[str, ...] = ()
    scope_resources: tuple[str, ...] = ()
    scope_diagnostics: tuple[str, ...] = ()
    output_kind: Literal["rich_text"] = "rich_text"
    traceability: Traceability = "required"
    review: ReviewPolicy = "none"
    accepted_output_fingerprint: str | None = None


@dataclass(frozen=True, slots=True)
class EvidenceBinding:
    output: str
    object_id: str
    object_fingerprint: str
    rationale: str
    field_id: str | None = None
    source_locator: str | None = None


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    block_id: str
    generator_id: str
    generator_version: str
    instruction: str
    parameters: dict[str, Any]
    scope: GenerationScope

    @property
    def inputs(self) -> dict[str, Any]:
        return {item.id: item.value for item in self.scope.inputs}


@dataclass(frozen=True, slots=True)
class GeneratorOutput:
    value: str
    evidence: tuple[dict[str, Any], ...] = ()


ContentGenerator = Callable[[GenerationRequest], GeneratorOutput | dict[str, Any] | str]


@dataclass(frozen=True, slots=True)
class GenerationResult:
    block_id: str
    generator_id: str
    generator_handler: str
    generator_version: str
    instruction_fingerprint: str
    parameter_fingerprint: str
    scope: GenerationScope
    value: str
    output_fingerprint: str
    evidence: tuple[EvidenceBinding, ...]
    review_status: Literal["not-required", "accepted"]
    fingerprint: str


def execute_generation(
    *,
    block_id: str,
    declaration: GenerationDeclaration,
    generator_handler: str,
    generator_version: str,
    generator_parameters: dict[str, Any],
    generator: ContentGenerator,
    scope: GenerationScope,
) -> GenerationResult:
    request = GenerationRequest(
        block_id=block_id,
        generator_id=declaration.generator_id,
        generator_version=generator_version,
        instruction=declaration.instruction,
        parameters=dict(generator_parameters),
        scope=scope,
    )
    try:
        raw = generator(request)
    except Exception as exc:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} failed: {exc}"
        ) from exc
    output = _normalize_output(raw, block_id)
    output_fingerprint = fingerprint_value(
        {"kind": declaration.output_kind, "value": output.value}
    )
    evidence = _evidence_bindings(output.evidence, scope, block_id)
    if declaration.traceability == "required" and not evidence:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} requires "
            "Evidence Binding"
        )
    review_status: Literal["not-required", "accepted"] = "not-required"
    if declaration.review == "required":
        if declaration.accepted_output_fingerprint != output_fingerprint:
            raise ContentError(
                f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} requires "
                f"accepted_output_fingerprint: {output_fingerprint}"
            )
        review_status = "accepted"
    instruction_fingerprint = fingerprint_value(declaration.instruction)
    parameter_fingerprint = fingerprint_value(dict(generator_parameters))
    result_value = {
        "block": block_id,
        "generator": declaration.generator_id,
        "handler": generator_handler,
        "version": generator_version,
        "instruction": instruction_fingerprint,
        "parameters": parameter_fingerprint,
        "scope": scope.fingerprint,
        "output": output_fingerprint,
        "evidence": [
            {
                "output": item.output,
                "object": item.object_id,
                "fingerprint": item.object_fingerprint,
                "rationale": item.rationale,
                "field": item.field_id,
                "locator": item.source_locator,
            }
            for item in evidence
        ],
        "review": review_status,
    }
    return GenerationResult(
        block_id=block_id,
        generator_id=declaration.generator_id,
        generator_handler=generator_handler,
        generator_version=generator_version,
        instruction_fingerprint=instruction_fingerprint,
        parameter_fingerprint=parameter_fingerprint,
        scope=scope,
        value=output.value,
        output_fingerprint=output_fingerprint,
        evidence=evidence,
        review_status=review_status,
        fingerprint=fingerprint_value(result_value),
    )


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
