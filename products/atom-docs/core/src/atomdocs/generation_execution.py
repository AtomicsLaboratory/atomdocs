"""Orchestrate deterministic generation, Model candidates, and accepted replay."""

from __future__ import annotations

from typing import Any, Literal

from atomdocs.errors import ContentError
from atomdocs.fingerprints import fingerprint_value
from atomdocs.generation_models import (
    ContentGenerator,
    EvidenceBinding,
    GenerationCandidate,
    GenerationDeclaration,
    GenerationRequest,
    GenerationResult,
    GenerationScope,
    GeneratorKind,
    GeneratorOutput,
    _accepted_source_value,
)
from atomdocs.generation_validation import (
    _evidence_bindings,
    _evidence_value,
    _normalized_runtime_metadata,
    _output_fingerprint,
    _validated_output,
)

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
    request = create_generation_request(
        block_id=block_id,
        declaration=declaration,
        generator_version=generator_version,
        generator_parameters=generator_parameters,
        scope=scope,
    )
    try:
        raw = generator(request)
    except Exception as exc:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} failed: {exc}"
        ) from exc
    output = _validated_output(raw, declaration, scope, block_id)
    output_fingerprint = _output_fingerprint(declaration, output.value)
    review_status: Literal["not-required", "accepted"] = "not-required"
    if declaration.review == "required":
        if declaration.accepted_output_fingerprint != output_fingerprint:
            raise ContentError(
                f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} requires "
                f"accepted_output_fingerprint: {output_fingerprint}"
            )
        review_status = "accepted"
    return _generation_result(
        request=request,
        generator_handler=generator_handler,
        value=output.value,
        output_fingerprint=output_fingerprint,
        evidence=output.evidence,
        review_status=review_status,
    )


def create_generation_request(
    *,
    block_id: str,
    declaration: GenerationDeclaration,
    generator_version: str,
    generator_parameters: dict[str, Any],
    scope: GenerationScope,
    generator_kind: GeneratorKind = "deterministic",
    provider_id: str | None = None,
    model: str | None = None,
) -> GenerationRequest:
    """Freeze the complete, closed request identity before any runtime call."""

    return GenerationRequest(
        block_id=block_id,
        generator_id=declaration.generator_id,
        generator_version=generator_version,
        instruction=declaration.instruction,
        parameters=dict(generator_parameters),
        scope=scope,
        generator_kind=generator_kind,
        provider_id=provider_id,
        model=model,
    )


def create_generation_candidate(
    *,
    declaration: GenerationDeclaration,
    request: GenerationRequest,
    provider_id: str,
    model: str,
    raw: GeneratorOutput | dict[str, Any] | str,
    response_id: str | None = None,
    usage: dict[str, Any] | None = None,
    cost: dict[str, Any] | None = None,
) -> GenerationCandidate:
    """Normalize one explicit Model response without authoring or accepting it."""

    if request.generator_kind != "model":
        raise ContentError(
            "[QG-CONTENT-GENERATION] only model generators create Candidates"
        )
    if request.provider_id != provider_id:
        raise ContentError(
            "[QG-CONTENT-GENERATION] Model Provider changed while generating "
            f"Block {request.block_id!r}"
        )
    if request.model and request.model != model:
        raise ContentError(
            "[QG-CONTENT-GENERATION] resolved Model does not match the Generator "
            f"contract for Block {request.block_id!r}"
        )
    output = _validated_output(raw, declaration, request.scope, request.block_id)
    output_fingerprint = _output_fingerprint(declaration, output.value)
    normalized_usage = _normalized_runtime_metadata(usage, "usage", request.block_id)
    normalized_cost = _normalized_runtime_metadata(cost, "cost", request.block_id)
    candidate_value = {
        "request": request.fingerprint,
        "provider": provider_id,
        "model": model,
        "output": output_fingerprint,
        "evidence": _evidence_value(output.evidence),
        "response": response_id,
        "usage": normalized_usage,
        "cost": normalized_cost,
    }
    return GenerationCandidate(
        request=request,
        provider_id=provider_id,
        model=model,
        value=output.value,
        output_fingerprint=output_fingerprint,
        evidence=output.evidence,
        response_id=response_id,
        usage=normalized_usage,
        cost=normalized_cost,
        fingerprint=fingerprint_value(candidate_value),
    )


def replay_accepted_generation(
    *,
    declaration: GenerationDeclaration,
    request: GenerationRequest,
) -> GenerationResult:
    """Validate and replay authored Model output without calling any runtime."""

    source = declaration.accepted_result
    if source is None:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Model Generated Block {request.block_id!r} "
            "requires an explicitly accepted_result; run generation in Atom Studio "
            "and accept one Candidate"
        )
    expected_source = _accepted_source_value(
        generator_id=source.generator_id,
        generator_version=source.generator_version,
        provider_id=source.provider_id,
        model=source.model,
        request_fingerprint=source.request_fingerprint,
        instruction_fingerprint=source.instruction_fingerprint,
        parameter_fingerprint=source.parameter_fingerprint,
        scope_fingerprint=source.scope_fingerprint,
        value=source.value,
        output_fingerprint=source.output_fingerprint,
        evidence=source.evidence,
        response_id=source.response_id,
        usage=source.usage,
        cost=source.cost,
    )
    if source.fingerprint != fingerprint_value(expected_source):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] accepted_result for Block "
            f"{request.block_id!r} has an invalid fingerprint"
        )
    _normalized_runtime_metadata(source.usage, "usage", request.block_id)
    _normalized_runtime_metadata(source.cost, "cost", request.block_id)
    mismatches = []
    if source.generator_id != request.generator_id:
        mismatches.append("generator")
    if source.generator_version != request.generator_version:
        mismatches.append("version")
    if source.provider_id != request.provider_id:
        mismatches.append("provider")
    if request.model and source.model != request.model:
        mismatches.append("model")
    if source.request_fingerprint != request.fingerprint:
        mismatches.append("request")
    if source.instruction_fingerprint != fingerprint_value(request.instruction):
        mismatches.append("instruction")
    if source.parameter_fingerprint != fingerprint_value(dict(request.parameters)):
        mismatches.append("parameters")
    if source.scope_fingerprint != request.scope.fingerprint:
        mismatches.append("scope")
    output_fingerprint = _output_fingerprint(declaration, source.value)
    if source.output_fingerprint != output_fingerprint:
        mismatches.append("output")
    if mismatches:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] accepted_result for Block "
            f"{request.block_id!r} is stale: {', '.join(mismatches)}; generate and "
            "accept a new Candidate"
        )
    raw_evidence = tuple(dict(item) for item in source.evidence)
    evidence = _evidence_bindings(raw_evidence, request.scope, request.block_id)
    if any(
        str(raw.get("object_fingerprint", "")) != binding.object_fingerprint
        for raw, binding in zip(raw_evidence, evidence, strict=True)
    ):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] accepted_result for Block "
            f"{request.block_id!r} has stale Evidence fingerprints"
        )
    if declaration.traceability == "required" and not evidence:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {request.block_id!r} requires "
            "Evidence Binding"
        )
    return _generation_result(
        request=request,
        generator_handler="model-provider",
        value=source.value,
        output_fingerprint=output_fingerprint,
        evidence=evidence,
        review_status="accepted",
        provider_id=source.provider_id,
        model=source.model,
        usage=source.usage,
        cost=source.cost,
    )


def _generation_result(
    *,
    request: GenerationRequest,
    generator_handler: str,
    value: str,
    output_fingerprint: str,
    evidence: tuple[EvidenceBinding, ...],
    review_status: Literal["not-required", "accepted"],
    provider_id: str | None = None,
    model: str | None = None,
    usage: dict[str, Any] | None = None,
    cost: dict[str, Any] | None = None,
) -> GenerationResult:
    instruction_fingerprint = fingerprint_value(request.instruction)
    parameter_fingerprint = fingerprint_value(dict(request.parameters))
    result_value = {
        "block": request.block_id,
        "generator": request.generator_id,
        "kind": request.generator_kind,
        "handler": generator_handler,
        "version": request.generator_version,
        "instruction": instruction_fingerprint,
        "parameters": parameter_fingerprint,
        "scope": request.scope.fingerprint,
        "request": request.fingerprint,
        "provider": provider_id,
        "model": model,
        "output": output_fingerprint,
        "evidence": _evidence_value(evidence),
        "review": review_status,
        "usage": usage,
        "cost": cost,
    }
    return GenerationResult(
        block_id=request.block_id,
        generator_id=request.generator_id,
        generator_handler=generator_handler,
        generator_version=request.generator_version,
        instruction_fingerprint=instruction_fingerprint,
        parameter_fingerprint=parameter_fingerprint,
        scope=request.scope,
        value=value,
        output_fingerprint=output_fingerprint,
        evidence=evidence,
        review_status=review_status,
        fingerprint=fingerprint_value(result_value),
        generator_kind=request.generator_kind,
        provider_id=provider_id,
        model=model,
        request_fingerprint=request.fingerprint,
        usage=dict(usage) if usage is not None else None,
        cost=dict(cost) if cost is not None else None,
    )
