"""Public facade for target-aware Presentation and renderer discovery."""

from atomdocs.presentation_lowering import RenderRequest, lower_content
from atomdocs.presentation_models import (
    Artifact,
    LoweredBlock,
    LoweredContent,
    NativeElementBinding,
    PhysicalStyle,
    PresentationProfile,
    Renderer,
    SemanticStyle,
    StyleBinding,
    TARGET_FORMATS,
    TargetChannel,
    TargetDocument,
    TargetFormat,
)
from atomdocs.presentation_profiles import load_channels, load_profile, load_target_format
from atomdocs.presentation_rendering import (
    load_renderer,
    render_target_document,
    target_document,
    validate_renderer,
    validate_target_document,
    write_artifact,
)

__all__ = [
    "Artifact",
    "LoweredBlock",
    "LoweredContent",
    "NativeElementBinding",
    "PhysicalStyle",
    "PresentationProfile",
    "RenderRequest",
    "Renderer",
    "SemanticStyle",
    "StyleBinding",
    "TARGET_FORMATS",
    "TargetChannel",
    "TargetDocument",
    "TargetFormat",
    "load_channels",
    "load_profile",
    "load_renderer",
    "load_target_format",
    "render_target_document",
    "lower_content",
    "target_document",
    "validate_renderer",
    "validate_target_document",
    "write_artifact",
]
