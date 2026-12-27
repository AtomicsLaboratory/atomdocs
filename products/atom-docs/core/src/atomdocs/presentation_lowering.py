"""Lower Content into a target-aware immutable presentation selection."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from atomdocs.content import Content
from atomdocs.fingerprints import fingerprint_value
from atomdocs.presentation_models import (
    LoweredBlock,
    LoweredContent,
    PresentationProfile,
)


def lower_content(
    content: Content,
    profile: PresentationProfile,
) -> LoweredContent:
    blocks = []
    for block in content.blocks:
        semantic, selector = profile.resolve_semantic_style(block)
        physical = profile.physical_style(semantic.id)
        blocks.append(
            LoweredBlock(
                id=block.id,
                kind=block.kind,
                role=block.role,
                style_selector=selector,
                semantic_style=semantic.id,
                physical_style=physical.native_id,
                physical_properties=dict(physical.properties),
                parent_id=block.parent_id,
                order=block.order,
            )
        )
    selected = tuple(blocks)
    value = {
        "target_format": profile.target_format.id,
        "content": content.fingerprint,
        "blocks": [
            {
                "id": block.id,
                "kind": block.kind,
                "role": block.role,
                "style_selector": block.style_selector,
                "semantic_style": block.semantic_style,
                "physical_style": block.physical_style,
                "physical_properties": block.physical_properties,
                "parent": block.parent_id,
                "order": block.order,
            }
            for block in selected
        ],
        "layout": dict(profile.layout),
    }
    return LoweredContent(
        target_format=profile.target_format.id,
        content_fingerprint=content.fingerprint,
        blocks=selected,
        layout=profile.layout,
        fingerprint=fingerprint_value(value),
    )


@dataclass(frozen=True, slots=True)
class RenderRequest:
    content: Content
    profile: PresentationProfile
    project_root: Path
    lowered: LoweredContent | None = None
    publication_metadata: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.lowered is None:
            object.__setattr__(
                self,
                "lowered",
                lower_content(self.content, self.profile),
            )
