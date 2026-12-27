"""Generation request, output, evidence, and replay value objects."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from atomdocs.fingerprints import fingerprint_value

Traceability = Literal["optional", "required"]
ReviewPolicy = Literal["none", "required"]
GeneratorKind = Literal["deterministic", "model"]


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
    ) -> GenerationScope:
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
    accepted_result: AcceptedGenerationSource | None = None
    segment_id: str | None = None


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
    generator_kind: GeneratorKind = "deterministic"
    provider_id: str | None = None
    model: str | None = None

    @property
    def inputs(self) -> dict[str, Any]:
        return {item.id: item.value for item in self.scope.inputs}

    @property
    def fingerprint(self) -> str:
        return fingerprint_value(
            {
                "block": self.block_id,
                "generator": self.generator_id,
                "kind": self.generator_kind,
                "version": self.generator_version,
                "instruction": fingerprint_value(self.instruction),
                "parameters": fingerprint_value(dict(self.parameters)),
                "scope": self.scope.fingerprint,
                "provider": self.provider_id,
                "model": self.model,
            }
        )


@dataclass(frozen=True, slots=True)
class GeneratorOutput:
    value: str
    evidence: tuple[dict[str, Any], ...] = ()


ContentGenerator = Callable[[GenerationRequest], GeneratorOutput | dict[str, Any] | str]


@dataclass(frozen=True, slots=True)
class _ValidatedOutput:
    value: str
    evidence: tuple[EvidenceBinding, ...]


@dataclass(frozen=True, slots=True)
class AcceptedGenerationSource:
    """Authored, normalized Model output accepted for deterministic replay."""

    generator_id: str
    generator_version: str
    provider_id: str
    model: str
    request_fingerprint: str
    instruction_fingerprint: str
    parameter_fingerprint: str
    scope_fingerprint: str
    value: str
    output_fingerprint: str
    evidence: tuple[dict[str, Any], ...]
    response_id: str | None = None
    usage: dict[str, Any] | None = None
    cost: dict[str, Any] | None = None
    fingerprint: str = ""


@dataclass(frozen=True, slots=True)
class GenerationCandidate:
    """Ephemeral Model output that may become an Accepted Generation Source."""

    request: GenerationRequest
    provider_id: str
    model: str
    value: str
    output_fingerprint: str
    evidence: tuple[EvidenceBinding, ...]
    response_id: str | None
    usage: dict[str, Any] | None
    cost: dict[str, Any] | None
    fingerprint: str

    def accepted_source(self) -> AcceptedGenerationSource:
        instruction_fingerprint = fingerprint_value(self.request.instruction)
        parameter_fingerprint = fingerprint_value(dict(self.request.parameters))
        evidence = tuple(
            {
                "output": item.output,
                "object_id": item.object_id,
                "object_fingerprint": item.object_fingerprint,
                "rationale": item.rationale,
                "field_id": item.field_id,
                "source_locator": item.source_locator,
            }
            for item in self.evidence
        )
        source_value = _accepted_source_value(
            generator_id=self.request.generator_id,
            generator_version=self.request.generator_version,
            provider_id=self.provider_id,
            model=self.model,
            request_fingerprint=self.request.fingerprint,
            instruction_fingerprint=instruction_fingerprint,
            parameter_fingerprint=parameter_fingerprint,
            scope_fingerprint=self.request.scope.fingerprint,
            value=self.value,
            output_fingerprint=self.output_fingerprint,
            evidence=evidence,
            response_id=self.response_id,
            usage=self.usage,
            cost=self.cost,
        )
        return AcceptedGenerationSource(
            **source_value,
            fingerprint=fingerprint_value(source_value),
        )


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
    generator_kind: GeneratorKind = "deterministic"
    provider_id: str | None = None
    model: str | None = None
    request_fingerprint: str = ""
    usage: dict[str, Any] | None = None
    cost: dict[str, Any] | None = None

def _accepted_source_value(
    *,
    generator_id: str,
    generator_version: str,
    provider_id: str,
    model: str,
    request_fingerprint: str,
    instruction_fingerprint: str,
    parameter_fingerprint: str,
    scope_fingerprint: str,
    value: str,
    output_fingerprint: str,
    evidence: tuple[dict[str, Any], ...],
    response_id: str | None,
    usage: dict[str, Any] | None,
    cost: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "generator_id": generator_id,
        "generator_version": generator_version,
        "provider_id": provider_id,
        "model": model,
        "request_fingerprint": request_fingerprint,
        "instruction_fingerprint": instruction_fingerprint,
        "parameter_fingerprint": parameter_fingerprint,
        "scope_fingerprint": scope_fingerprint,
        "value": value,
        "output_fingerprint": output_fingerprint,
        "evidence": evidence,
        "response_id": response_id,
        "usage": usage,
        "cost": cost,
    }
