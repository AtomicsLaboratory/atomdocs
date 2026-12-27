"""Load and validate Presentation Profiles and Target Channels."""

from __future__ import annotations

import json
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from atomdocs.contracts import (
    ChannelSpec,
    NativeElementBindingTableSpec,
    PresentationSpec,
    RegisteredStyleTableSpec,
    StyleArchitectureSpec,
    StyleBindingTableSpec,
)
from atomdocs.errors import PresentationError
from atomdocs.fingerprints import fingerprint_bytes, fingerprint_value
from atomdocs.presentation_models import (
    NativeElementBinding,
    PhysicalStyle,
    PresentationProfile,
    SemanticStyle,
    StyleBinding,
    TARGET_FORMATS,
    TargetChannel,
    TargetFormat,
)
from atomdocs.style_normalization import load_style_normalizer


def load_target_format(identity: str) -> TargetFormat:
    """Resolve a format contract without importing its implementation into Core."""
    if identity in TARGET_FORMATS:
        return TARGET_FORMATS[identity]
    installed = tuple(entry_points(group="atomdocs.target_formats", name=identity))
    if len(installed) != 1:
        remedy = (
            "Install the format provider in the active environment."
            if not installed
            else "Remove duplicate format providers from the active environment."
        )
        raise PresentationError(
            f"[QG-PRESENTATION-PROFILE] Target Format {identity!r} requires exactly one "
            f"installed contract, found {len(installed)}. {remedy}",
            subject=identity,
            details={
                "entry_point_group": "atomdocs.target_formats",
                "provider_count": len(installed),
                "providers": sorted(getattr(ep, "value", "unknown") for ep in installed),
            },
        )
    try:
        contract = installed[0].load()
    except (ImportError, AttributeError) as exc:
        raise PresentationError(
            f"[QG-PRESENTATION-PROFILE] Cannot load Target Format {identity!r}: {exc}",
            subject=identity,
        ) from exc
    if (not isinstance(contract, TargetFormat) or contract.id != identity
            or not contract.mime_type or not contract.extension.startswith(".")
            or "/" in contract.extension or "\\" in contract.extension
            or not isinstance(contract.capabilities, frozenset)):
        raise PresentationError("[QG-PRESENTATION-PROFILE] invalid extension Target Format contract")
    return contract


def load_profile(
    profile_id: str,
    spec: PresentationSpec,
    architecture: StyleArchitectureSpec,
    project_root: Path,
) -> PresentationProfile:
    target_format = load_target_format(spec.target_format)
    output = _local_output(project_root, spec.output)
    if output.suffix.lower() != target_format.extension:
        raise PresentationError(
            f"[QG-PRESENTATION-PROFILE] output for {target_format.id!r} must end "
            f"with {target_format.extension}"
        )
    template = (
        _local_file(project_root, architecture.template)
        if architecture.template
        else None
    )
    template_fingerprint = (
        fingerprint_bytes(template.read_bytes()) if template is not None else None
    )
    engineering_paths = {
        name: _local_file(project_root, value)
        for name, value in (
            ("reference", architecture.reference),
            ("content", architecture.content),
            ("inspection", architecture.inspection),
            ("qualification", architecture.qualification),
        )
        if value is not None
    }
    style_source = _local_file(project_root, architecture.registered_styles)
    binding_source = _local_file(project_root, architecture.bindings)
    style_table = _load_yaml_contract(style_source, RegisteredStyleTableSpec)
    binding_table = _load_yaml_contract(binding_source, StyleBindingTableSpec)
    normalized_style_source = (
        _local_file(project_root, architecture.normalized_styles)
        if architecture.normalized_styles
        else None
    )
    native_binding_source = (
        _local_file(project_root, architecture.native_bindings)
        if architecture.native_bindings
        else None
    )
    native_binding_table = (
        _load_yaml_contract(native_binding_source, NativeElementBindingTableSpec)
        if native_binding_source is not None
        else None
    )
    normalized_style_table = (
        _load_yaml_contract(normalized_style_source, RegisteredStyleTableSpec)
        if normalized_style_source is not None
        else None
    )
    if style_table.target_format != target_format.id:
        raise PresentationError(
            "[QG-PRESENTATION-STYLE] registered style table target format "
            f"{style_table.target_format!r} does not match {target_format.id!r}"
        )
    if (
        normalized_style_table is not None
        and normalized_style_table.target_format != target_format.id
    ):
        raise PresentationError(
            "[QG-PRESENTATION-STYLE] normalized style table target format "
            f"{normalized_style_table.target_format!r} does not match "
            f"{target_format.id!r}"
        )
    if native_binding_table is not None:
        available_native_styles = (
            normalized_style_table.registered_styles
            if normalized_style_table is not None
            else style_table.registered_styles
        )
        unknown_native_styles = {
            binding.registered_style
            for binding in native_binding_table.bindings.values()
        } - set(available_native_styles)
        if unknown_native_styles:
            raise PresentationError(
                "[QG-PRESENTATION-STYLE] native bindings select unknown "
                f"normalized Styles: {sorted(unknown_native_styles)}"
            )
    engineering_fingerprints = {
        name: fingerprint_bytes(path.read_bytes())
        for name, path in sorted(engineering_paths.items())
    }
    if architecture.normalizer is not None:
        if architecture.normalizer != target_format.id:
            raise PresentationError(
                "[QG-PRESENTATION-QUALIFICATION] Style Normalizer "
                f"{architecture.normalizer!r} does not match Target Format "
                f"{target_format.id!r}"
            )
        selected_normalizer = load_style_normalizer(
            engineering_paths["reference"], required=architecture.normalizer
        )
        _validate_engineering_qualification(
            reference=engineering_paths["reference"],
            template=template,
            inspection=engineering_paths["inspection"],
            qualification=engineering_paths["qualification"],
            normalized_style_table=normalized_style_table,
            native_binding_table=native_binding_table,
            normalizer_id=selected_normalizer.id,
            normalizer_version=selected_normalizer.version,
        )
    bindings = tuple(
        StyleBinding(selector, registered_style)
        for selector, registered_style in binding_table.bindings.items()
    )
    unknown_styles = set(binding_table.bindings.values()) - set(
        style_table.registered_styles
    )
    if unknown_styles:
        raise PresentationError(
            "[QG-PRESENTATION-STYLE] bindings select unknown registered Styles: "
            f"{sorted(unknown_styles)}"
        )
    semantic_styles = tuple(
        SemanticStyle(
            style_id,
            frozenset(registered.element_types),
            _freeze_dict(registered.intents),
            frozenset(registered.required_capabilities),
        )
        for style_id, registered in sorted(style_table.registered_styles.items())
    )
    physical = tuple(
        PhysicalStyle(
            style_id,
            target_format.id,
            registered.native_id,
            _freeze_dict(registered.properties),
        )
        for style_id, registered in sorted(style_table.registered_styles.items())
    )
    style_fingerprint = fingerprint_bytes(style_source.read_bytes())
    binding_fingerprint = fingerprint_bytes(binding_source.read_bytes())
    normalized_style_fingerprint = (
        fingerprint_bytes(normalized_style_source.read_bytes())
        if normalized_style_source is not None
        else None
    )
    native_binding_fingerprint = (
        fingerprint_bytes(native_binding_source.read_bytes())
        if native_binding_source is not None
        else None
    )
    profile_value = {
        **spec.model_dump(mode="json"),
        "style_architecture": architecture.model_dump(mode="json"),
        "style_fingerprint": style_fingerprint,
        "binding_fingerprint": binding_fingerprint,
        "template_fingerprint": template_fingerprint,
        "normalized_style_fingerprint": normalized_style_fingerprint,
        "native_binding_fingerprint": native_binding_fingerprint,
        "engineering_fingerprints": engineering_fingerprints,
    }
    profile_value["id"] = profile_id
    return PresentationProfile(
        id=profile_id,
        version=spec.version,
        fingerprint=fingerprint_value(profile_value),
        target_format=target_format,
        renderer=spec.renderer or target_format.id,
        output=output,
        template=template,
        template_fingerprint=template_fingerprint,
        semantic_styles=semantic_styles,
        style_bindings=bindings,
        physical_styles=physical,
        style_source=style_source,
        style_fingerprint=style_fingerprint,
        binding_source=binding_source,
        binding_fingerprint=binding_fingerprint,
        normalized_style_source=normalized_style_source,
        normalized_style_fingerprint=normalized_style_fingerprint,
        native_binding_source=native_binding_source,
        native_binding_fingerprint=native_binding_fingerprint,
        native_bindings=tuple(
            NativeElementBinding(
                id=binding_id,
                kind=binding.kind,
                target=binding.target,
                registered_style=binding.registered_style,
            )
            for binding_id, binding in sorted(
                native_binding_table.bindings.items()
                if native_binding_table is not None
                else ()
            )
        ),
        layout=_freeze_dict(spec.layout),
        options=_freeze_dict(spec.options),
    )


def _load_yaml_contract(path: Path, contract: type[Any]) -> Any:
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
        return contract.model_validate(payload)
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        raise PresentationError(
            f"[QG-PRESENTATION-STYLE] invalid external style asset {path}: {exc}"
        ) from exc


def _load_json_object(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PresentationError(
            f"[QG-PRESENTATION-QUALIFICATION] invalid JSON asset {path}: {exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise PresentationError(
            f"[QG-PRESENTATION-QUALIFICATION] JSON asset must be an object: {path}"
        )
    return payload


def _validate_engineering_qualification(
    *,
    reference: Path,
    template: Path | None,
    inspection: Path,
    qualification: Path,
    normalized_style_table: RegisteredStyleTableSpec | None,
    native_binding_table: NativeElementBindingTableSpec | None,
    normalizer_id: str,
    normalizer_version: str,
) -> None:
    if template is None or normalized_style_table is None or native_binding_table is None:
        raise PresentationError(
            "[QG-PRESENTATION-QUALIFICATION] normalized Style Architecture is incomplete"
        )
    inspection_document = _load_json_object(inspection)
    qualification_document = _load_json_object(qualification)
    reference_fingerprint = fingerprint_bytes(reference.read_bytes())
    template_fingerprint = fingerprint_bytes(template.read_bytes())
    try:
        qualification_is_exact = (
            qualification_document["schema_version"] == "1"
            and qualification_document["kind"] == "exact-rendering-qualification"
            and qualification_document["status"] == "qualified"
            and qualification_document["exact"] is True
            and qualification_document["changed_pixels"] == 0
            and qualification_document["reference_pages"]
            == qualification_document["candidate_pages"]
            and qualification_document["source_fingerprint"]
            == reference_fingerprint
            and qualification_document["normalized_fingerprint"]
            == template_fingerprint
            and qualification_document["normalizer"]
            == {"id": normalizer_id, "version": normalizer_version}
        )
        inspection_matches = (
            inspection_document["schema_version"] == "1"
            and inspection_document["kind"]
            == "template-normalization-inspection"
            and inspection_document["source_fingerprint"] == reference_fingerprint
            and inspection_document["normalized_fingerprint"]
            == template_fingerprint
            and inspection_document["normalizer"]
            == {"id": normalizer_id, "version": normalizer_version}
        )
        coverage = inspection_document["coverage"]
        architecture_matches = (
            coverage["free_style_element_count"] == 0
            and coverage["styled_element_count"]
            == len(native_binding_table.bindings)
            and coverage["registered_style_count"]
            == len(normalized_style_table.registered_styles)
        )
    except (KeyError, TypeError) as exc:
        raise PresentationError(
            "[QG-PRESENTATION-QUALIFICATION] engineering evidence is incomplete"
        ) from exc
    if not qualification_is_exact:
        raise PresentationError(
            "[QG-PRESENTATION-QUALIFICATION] exact qualification does not match "
            "the current Reference and Template"
        )
    if not inspection_matches or not architecture_matches:
        raise PresentationError(
            "[QG-PRESENTATION-QUALIFICATION] inspection coverage does not match "
            "the current normalized Style and Binding assets"
        )


def load_channels(
    specs: dict[str, ChannelSpec],
) -> dict[str, TargetChannel]:
    return {
        channel_id: TargetChannel(
            id=channel_id,
            version=spec.version,
            presentation_ids=spec.presentations,
            default_presentation_id=spec.default or spec.presentations[0],
            constraints=_freeze_dict(spec.constraints),
            fingerprint=fingerprint_value(
                {"id": channel_id, **spec.model_dump(mode="json")}
            ),
        )
        for channel_id, spec in specs.items()
    }

def _local_output(root: Path, value: Path) -> Path:
    path = (root / value).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise PresentationError(
            f"[QG-PRESENTATION-PROFILE] Artifact output escapes project: {value}"
        ) from exc
    return path


def _local_file(root: Path, value: Path) -> Path:
    path = (root / value).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise PresentationError(
            f"[QG-PRESENTATION-PROFILE] Presentation Template escapes project: {value}"
        ) from exc
    if not path.is_file():
        raise PresentationError(
            f"[QG-PRESENTATION-PROFILE] Presentation Template not found: {path}"
        )
    return path


def _freeze_dict(value: dict[str, Any]) -> dict[str, Any]:
    def freeze(item: Any) -> Any:
        if isinstance(item, dict):
            return {key: freeze(child) for key, child in item.items()}
        if isinstance(item, (list, tuple)):
            return tuple(freeze(child) for child in item)
        return item

    return {key: freeze(item) for key, item in value.items()}
