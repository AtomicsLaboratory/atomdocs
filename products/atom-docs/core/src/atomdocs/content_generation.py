"""Parse and serialize accepted Content Generation declarations."""

from __future__ import annotations

from typing import Any

from atomdocs.errors import ContentError
from atomdocs.generation import AcceptedGenerationSource, GenerationDeclaration


def _generation_declaration(
    raw: dict[str, Any],
    block_id: str,
) -> GenerationDeclaration:
    value = raw.get("generation")
    if not isinstance(value, dict):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} "
            "requires a generation object"
        )
    generator_id = str(value.get("generator", "")).strip()
    instruction = str(value.get("instruction", "")).strip()
    scope = value.get("scope", {})
    if not generator_id or not instruction or not isinstance(scope, dict):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} requires "
            "generator, instruction and scope"
        )

    def identities(name: str) -> tuple[str, ...]:
        selected = scope.get(name, ())
        if not isinstance(selected, (list, tuple)) or any(
            not str(item).strip() for item in selected
        ):
            raise ContentError(
                f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} "
                f"scope.{name} must be a sequence of ids"
            )
        result = tuple(str(item).strip() for item in selected)
        if len(set(result)) != len(result):
            raise ContentError(
                f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} "
                f"scope.{name} contains duplicates"
            )
        return result

    traceability = str(value.get("traceability", "required"))
    review = str(value.get("review", "none"))
    segment_id = value.get("segment_id")
    if segment_id is not None and not isinstance(segment_id, str):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} "
            "segment_id must be a string"
        )
    if traceability not in {"optional", "required"}:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} has "
            f"invalid traceability {traceability!r}"
        )
    if review not in {"none", "required"}:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] Generated Block {block_id!r} has "
            f"invalid review policy {review!r}"
        )
    return GenerationDeclaration(
        generator_id=generator_id,
        instruction=instruction,
        scope_slots=identities("slots"),
        scope_blocks=identities("blocks"),
        scope_resources=identities("resources"),
        scope_diagnostics=identities("diagnostics"),
        traceability=traceability,  # type: ignore[arg-type]
        review=review,  # type: ignore[arg-type]
        accepted_output_fingerprint=(
            str(value["accepted_output_fingerprint"])
            if value.get("accepted_output_fingerprint")
            else None
        ),
        accepted_result=_accepted_generation_source(
            value.get("accepted_result"),
            block_id,
        ),
        segment_id=segment_id,
    )


def _accepted_generation_source(
    raw: Any,
    block_id: str,
) -> AcceptedGenerationSource | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] accepted_result for Block {block_id!r} "
            "must be an object"
        )
    allowed = {
        "generator_id",
        "generator_version",
        "provider_id",
        "model",
        "request_fingerprint",
        "instruction_fingerprint",
        "parameter_fingerprint",
        "scope_fingerprint",
        "value",
        "output_fingerprint",
        "evidence",
        "response_id",
        "usage",
        "cost",
        "fingerprint",
    }
    unknown = set(raw) - allowed
    if unknown:
        raise ContentError(
            f"[QG-CONTENT-GENERATION] accepted_result for Block {block_id!r} "
            f"contains unsupported fields: {sorted(unknown)}"
        )

    def required(name: str) -> str:
        selected = raw.get(name)
        if not isinstance(selected, str) or not selected.strip():
            raise ContentError(
                f"[QG-CONTENT-GENERATION] accepted_result for Block "
                f"{block_id!r} requires {name}"
            )
        return selected

    evidence = raw.get("evidence", [])
    if not isinstance(evidence, list) or not all(
        isinstance(item, dict) for item in evidence
    ):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] accepted_result for Block {block_id!r} "
            "evidence must be a sequence of objects"
        )
    normalized_evidence: list[dict[str, Any]] = []
    evidence_fields = {
        "output",
        "object_id",
        "object_fingerprint",
        "rationale",
        "field_id",
        "source_locator",
    }
    for item in evidence:
        if set(item) - evidence_fields:
            raise ContentError(
                f"[QG-CONTENT-GENERATION] accepted_result for Block "
                f"{block_id!r} has unsupported Evidence fields"
            )
        normalized_evidence.append(dict(item))
    usage = raw.get("usage")
    cost = raw.get("cost")
    if usage is not None and not isinstance(usage, dict):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] accepted_result for Block {block_id!r} "
            "usage must be an object"
        )
    if cost is not None and not isinstance(cost, dict):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] accepted_result for Block {block_id!r} "
            "cost must be an object"
        )
    response_id = raw.get("response_id")
    if response_id is not None and not isinstance(response_id, str):
        raise ContentError(
            f"[QG-CONTENT-GENERATION] accepted_result for Block {block_id!r} "
            "response_id must be a string"
        )
    return AcceptedGenerationSource(
        generator_id=required("generator_id"),
        generator_version=required("generator_version"),
        provider_id=required("provider_id"),
        model=required("model"),
        request_fingerprint=required("request_fingerprint"),
        instruction_fingerprint=required("instruction_fingerprint"),
        parameter_fingerprint=required("parameter_fingerprint"),
        scope_fingerprint=required("scope_fingerprint"),
        value=required("value"),
        output_fingerprint=required("output_fingerprint"),
        evidence=tuple(normalized_evidence),
        response_id=response_id,
        usage=dict(usage) if usage is not None else None,
        cost=dict(cost) if cost is not None else None,
        fingerprint=required("fingerprint"),
    )


def _generation_document(
    declaration: GenerationDeclaration,
) -> dict[str, Any]:
    return {
        "generator": declaration.generator_id,
        "instruction": declaration.instruction,
        "scope": {
            "slots": list(declaration.scope_slots),
            "blocks": list(declaration.scope_blocks),
            "resources": list(declaration.scope_resources),
            "diagnostics": list(declaration.scope_diagnostics),
        },
        "output_kind": declaration.output_kind,
        "traceability": declaration.traceability,
        "review": declaration.review,
        **({"segment_id": declaration.segment_id} if declaration.segment_id else {}),
        **(
            {"accepted_output_fingerprint": declaration.accepted_output_fingerprint}
            if declaration.accepted_output_fingerprint
            else {}
        ),
        **(
            {"accepted_result": _accepted_generation_document(declaration.accepted_result)}
            if declaration.accepted_result is not None
            else {}
        ),
    }


def _accepted_generation_document(
    source: AcceptedGenerationSource,
) -> dict[str, Any]:
    return {
        "generator_id": source.generator_id,
        "generator_version": source.generator_version,
        "provider_id": source.provider_id,
        "model": source.model,
        "request_fingerprint": source.request_fingerprint,
        "instruction_fingerprint": source.instruction_fingerprint,
        "parameter_fingerprint": source.parameter_fingerprint,
        "scope_fingerprint": source.scope_fingerprint,
        "value": source.value,
        "output_fingerprint": source.output_fingerprint,
        "evidence": [dict(item) for item in source.evidence],
        "response_id": source.response_id,
        "usage": source.usage,
        "cost": source.cost,
        "fingerprint": source.fingerprint,
    }
