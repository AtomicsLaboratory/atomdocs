"""Evidence emitted by successful cross-layer Quality Gates."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


GateLayer = Literal["ingestion", "data", "composition", "publication"]


@dataclass(frozen=True, slots=True)
class QualityGateResult:
    id: str
    layer: GateLayer
    subject: str
    passed: bool = True


@dataclass(frozen=True, slots=True)
class QualityReport:
    results: tuple[QualityGateResult, ...]

    @property
    def passed(self) -> bool:
        return all(result.passed for result in self.results)

    def gate(self, gate_id: str, subject: str | None = None) -> QualityGateResult:
        try:
            return next(
                result
                for result in self.results
                if result.id == gate_id
                and (subject is None or result.subject == subject)
            )
        except StopIteration as exc:
            raise KeyError((gate_id, subject)) from exc
