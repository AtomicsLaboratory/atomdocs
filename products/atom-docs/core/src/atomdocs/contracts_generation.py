"""Manifest contract for deterministic and Model-backed Generators."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class GeneratorSpec(BaseModel):
    """Select one deterministic handler or one explicitly configured model provider."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["deterministic", "model"] = "deterministic"
    handler: str | None = None
    provider: str | None = None
    model: str | None = None
    version: str = "1"
    parameters: dict[str, Any] = Field(default_factory=dict)

    @field_validator("handler", "provider", "model")
    @classmethod
    def trims_optional_identity(cls, value: str | None) -> str | None:
        if value is None:
            return None
        selected = value.strip()
        return selected or None

    @field_validator("version")
    @classmethod
    def has_generator_identity(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("generator version must not be empty")
        return value.strip()

    @model_validator(mode="after")
    def parameters_do_not_contain_credentials(self) -> "GeneratorSpec":
        secret_markers = ("api_key", "authorization", "credential", "password", "secret", "token")

        def find_secret(value: Any, path: str = "parameters") -> str | None:
            if isinstance(value, dict):
                for key, item in value.items():
                    selected = str(key).casefold()
                    child = f"{path}.{key}"
                    token_count_parameter = selected.replace("-", "_") in {
                        "max_tokens",
                        "max_output_tokens",
                        "min_tokens",
                        "num_tokens",
                        "token_budget",
                        "token_limit",
                    }
                    if not token_count_parameter and any(
                        marker in selected for marker in secret_markers
                    ):
                        return child
                    nested = find_secret(item, child)
                    if nested:
                        return nested
            elif isinstance(value, (list, tuple)):
                for index, item in enumerate(value):
                    nested = find_secret(item, f"{path}[{index}]")
                    if nested:
                        return nested
            return None

        selected = find_secret(self.parameters)
        if selected:
            raise ValueError(f"generator credentials must not enter manifest: {selected}")
        if self.kind == "deterministic":
            if self.handler is None:
                raise ValueError("deterministic generator requires a handler")
            if self.provider is not None or self.model is not None:
                raise ValueError(
                    "deterministic generator must not select a Model Provider"
                )
        else:
            if self.provider is None:
                raise ValueError("model generator requires a provider")
            if self.handler is not None:
                raise ValueError("model generator must not select a plugin handler")
        return self
