"""Project working-language translations for registered Data entities."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from atomdocs.contracts import ProjectMetadataSpec
from atomdocs.errors import ProjectError
from atomdocs.plugins import DomainPlugin


class ModelTranslation(BaseModel):
    """One registered Model and all of its AtomDocs Field translations."""

    model_config = ConfigDict(extra="forbid")

    label: str
    fields: dict[str, str] = Field(default_factory=dict)

    @field_validator("label")
    @classmethod
    def label_is_not_empty(cls, value: str) -> str:
        selected = value.strip()
        if not selected:
            raise ValueError("Model translation label must not be empty")
        return selected

    @field_validator("fields")
    @classmethod
    def field_labels_are_not_empty(cls, value: dict[str, str]) -> dict[str, str]:
        invalid = sorted(
            field_id
            for field_id, label in value.items()
            if not field_id.strip() or not label.strip()
        )
        if invalid:
            raise ValueError(
                "Field translation ids and labels must not be empty: "
                f"{invalid}"
            )
        return {
            field_id.strip(): label.strip()
            for field_id, label in value.items()
        }


class ProjectTranslations(BaseModel):
    """Translations selected by one Project working language."""

    model_config = ConfigDict(extra="forbid")

    language: str
    models: dict[str, ModelTranslation]

    @field_validator("language")
    @classmethod
    def language_is_not_empty(cls, value: str) -> str:
        selected = value.strip()
        if not selected:
            raise ValueError("i18n language must not be empty")
        return selected

    def model_label(self, model_id: str) -> str:
        return self.models[model_id].label

    def field_label(self, model_id: str, field_id: str) -> str:
        return self.models[model_id].fields[field_id]


def load_project_translations(
    project_root: Path,
    metadata: ProjectMetadataSpec,
    plugin: DomainPlugin,
) -> ProjectTranslations | None:
    """Load and completely validate the configured working-language catalog."""

    if metadata.working_language is None or metadata.i18n is None:
        return None
    path = _project_file(project_root, metadata.i18n)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        translations = ProjectTranslations.model_validate(raw)
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        raise ProjectError(
            f"[QG-PROJECT-I18N] invalid i18n file {path}: {exc}"
        ) from exc
    if translations.language != metadata.working_language:
        raise ProjectError(
            "[QG-PROJECT-I18N] i18n language "
            f"{translations.language!r} does not match working language "
            f"{metadata.working_language!r}"
        )
    _validate_coverage(translations, plugin)
    return translations


def _validate_coverage(
    translations: ProjectTranslations,
    plugin: DomainPlugin,
) -> None:
    expected_models = set(plugin.models)
    translated_models = set(translations.models)
    missing_models = sorted(expected_models - translated_models)
    unknown_models = sorted(translated_models - expected_models)
    if missing_models:
        raise ProjectError(
            "[QG-PROJECT-I18N] working language "
            f"{translations.language!r} does not translate Models: "
            f"{', '.join(missing_models)}"
        )
    if unknown_models:
        raise ProjectError(
            "[QG-PROJECT-I18N] working language "
            f"{translations.language!r} translates unknown Models: "
            f"{', '.join(unknown_models)}"
        )
    for model_id, model_type in plugin.models.items():
        expected_fields = {
            *model_type.model_fields,
            *model_type.model_computed_fields,
        }
        translated_fields = set(translations.models[model_id].fields)
        missing_fields = sorted(expected_fields - translated_fields)
        unknown_fields = sorted(translated_fields - expected_fields)
        if missing_fields:
            raise ProjectError(
                "[QG-PROJECT-I18N] working language "
                f"{translations.language!r} does not translate Fields in "
                f"Model {model_id!r}: {', '.join(missing_fields)}"
            )
        if unknown_fields:
            raise ProjectError(
                "[QG-PROJECT-I18N] working language "
                f"{translations.language!r} translates unknown Fields in "
                f"Model {model_id!r}: {', '.join(unknown_fields)}"
            )


def _project_file(project_root: Path, reference: Path) -> Path:
    path = (project_root / reference).resolve()
    if not path.is_relative_to(project_root):
        raise ProjectError(
            "[QG-PROJECT-I18N] i18n file escapes the project root: "
            f"{reference}"
        )
    if not path.is_file():
        raise ProjectError(f"[QG-PROJECT-I18N] i18n file not found: {path}")
    return path
