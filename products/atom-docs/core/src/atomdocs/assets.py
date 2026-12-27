"""Derived, filesystem-backed Project Asset index."""

from __future__ import annotations

import inspect
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Literal

from atomdocs.content import load_template
from atomdocs.contracts import ProjectManifest
from atomdocs.fingerprints import fingerprint_bytes, fingerprint_value
from atomdocs.plugins import DomainPlugin


AssetKind = Literal[
    "source",
    "connector",
    "model",
    "i18n",
    "policy",
    "content-template",
    "content-material",
    "content-resource",
    "content-draft",
    "generation-spec",
    "generator",
    "style-architecture",
    "presentation-profile",
    "target-channel",
    "project-export",
]


@dataclass(frozen=True, slots=True)
class ProjectAsset:
    id: str
    kind: AssetKind
    logical_id: str
    source: str
    provider: str
    version: str
    fingerprint: str
    editable: bool
    status: Literal["active", "deprecated"] = "active"
    depends_on: tuple[str, ...] = ()
    used_by: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AssetIndex:
    assets: tuple[ProjectAsset, ...]
    fingerprint: str

    def asset(self, asset_id: str) -> ProjectAsset:
        try:
            return next(asset for asset in self.assets if asset.id == asset_id)
        except StopIteration as exc:
            raise KeyError(asset_id) from exc

    def by_kind(self, kind: AssetKind) -> tuple[ProjectAsset, ...]:
        return tuple(asset for asset in self.assets if asset.kind == kind)


def build_asset_index(
    project_root: Path,
    manifest: ProjectManifest,
    plugin: DomainPlugin,
) -> AssetIndex:
    manifest_source = "atomdocs.yaml"
    selected: list[ProjectAsset] = []
    for dataset_id, dataset in manifest.datasets.items():
        for source_id, source in dataset.sources.items():
            logical_id = f"{dataset_id}/{source_id}"
            selected.append(
                _asset(
                    "source",
                    logical_id,
                    manifest_source,
                    "project",
                    str(getattr(source, "version", None) or "1"),
                    source.model_dump(mode="json"),
                    True,
                )
            )
    for connector_id, connector in manifest.connectors.items():
        selected.append(
            _asset(
                "connector",
                connector_id,
                manifest_source,
                plugin.id,
                "1",
                connector.model_dump(mode="json"),
                True,
            )
        )
    for model_id, model in plugin.models.items():
        selected.append(
            _asset(
                "model",
                model_id,
                _object_source(model, project_root),
                plugin.id,
                "1",
                model.model_json_schema(),
                _object_editable(model, project_root),
            )
        )
    if (
        manifest.metadata.working_language is not None
        and manifest.metadata.i18n is not None
    ):
        i18n_path = (project_root / manifest.metadata.i18n).resolve()
        selected.append(
            _asset(
                "i18n",
                manifest.metadata.working_language,
                i18n_path.relative_to(project_root).as_posix(),
                "project",
                "1",
                i18n_path.read_text(encoding="utf-8"),
                True,
                depends_on=tuple(
                    _asset_id("model", model_id)
                    for model_id in sorted(plugin.models)
                ),
            )
        )
    policy_files = _policy_files(project_root, manifest, plugin)
    if policy_files:
        selected.append(
            _asset(
                "policy",
                "project",
                ",".join(path.relative_to(project_root).as_posix() for path in policy_files),
                plugin.id,
                "1",
                [
                    [path.relative_to(project_root).as_posix(), fingerprint_bytes(path.read_bytes())]
                    for path in policy_files
                ],
                True,
            )
        )
    for template_id, spec in manifest.content.templates.items():
        selected.append(
            _asset(
                "content-template",
                template_id,
                _template_source(spec.source, project_root, plugin.template_dirs),
                plugin.id,
                "1",
                spec.model_dump(mode="json"),
                True,
            )
        )
    for material_id, spec in manifest.content.materials.items():
        content_path = (project_root / spec.content).resolve()
        material_dependency = (
            (_asset_id("source", f"{spec.dataset}/{spec.source}"),)
            if spec.dataset and spec.source
            else ()
        )
        selected.append(
            _asset(
                "content-material",
                material_id,
                spec.content,
                "project",
                "1",
                content_path.read_text(encoding="utf-8"),
                False,
                depends_on=material_dependency,
            )
        )
        assets_dir = (project_root / spec.assets).resolve() if spec.assets else None
        if assets_dir is not None and assets_dir.is_dir():
            for path in sorted(item for item in assets_dir.rglob("*") if item.is_file()):
                logical_id = f"{material_id}/{path.relative_to(assets_dir).as_posix()}"
                selected.append(
                    _asset(
                        "content-resource",
                        logical_id,
                        path.relative_to(project_root).as_posix(),
                        "project",
                        "1",
                        fingerprint_bytes(path.read_bytes()),
                        False,
                        depends_on=(_asset_id("content-material", material_id),),
                    )
                )
    for draft_id, spec in manifest.content.drafts.items():
        template = load_template(
            manifest.content,
            project_root,
            plugin.template_dirs,
            source=spec.source,
        )
        draft_dependencies = (
            (_asset_id("content-template", spec.template),)
            if spec.template
            else ()
        )
        selected.append(
            _asset(
                "content-draft",
                draft_id,
                _template_source(spec.source, project_root, plugin.template_dirs),
                "project",
                template.version,
                {
                    "draft": spec.model_dump(mode="json"),
                    "blocks": [definition.id for definition in template.graph.nodes],
                },
                True,
                depends_on=draft_dependencies,
            )
        )
        for definition in template.graph.nodes:
            if definition.generation is None:
                continue
            generation_id = f"{draft_id}/{definition.id}"
            selected.append(
                _asset(
                    "generation-spec",
                    generation_id,
                    _template_source(spec.source, project_root, plugin.template_dirs),
                    plugin.id,
                    template.version,
                    {
                        "block": definition.id,
                        "generation": asdict(definition.generation),
                    },
                    True,
                    depends_on=(
                        _asset_id("content-draft", draft_id),
                        _asset_id("generator", definition.generation.generator_id),
                    ),
                )
            )
    for generator_id, generator in manifest.generators.items():
        selected.append(
            _asset(
                "generator",
                generator_id,
                manifest_source,
                plugin.id,
                generator.version,
                {
                    **generator.model_dump(mode="json"),
                    "implementation": (
                        _callable_fingerprint(
                            plugin.generators.get(generator.handler or "")
                        )
                        if generator.kind == "deterministic"
                        else None
                    ),
                },
                True,
            )
        )
    for architecture_id, architecture in manifest.style_architectures.items():
        files = {
            name: _project_file(project_root, path)
            for name, path in (
                ("reference", architecture.reference),
                ("template", architecture.template),
                ("content", architecture.content),
                ("registered_styles", architecture.registered_styles),
                ("bindings", architecture.bindings),
                ("inspection", architecture.inspection),
                ("qualification", architecture.qualification),
                ("normalized_styles", architecture.normalized_styles),
                ("native_bindings", architecture.native_bindings),
            )
            if path is not None
        }
        selected.append(
            _asset(
                "style-architecture",
                architecture_id,
                ",".join(
                    path.relative_to(project_root).as_posix()
                    for path in files.values()
                ),
                architecture.normalizer or "project",
                architecture.version,
                {
                    "target_format": architecture.target_format,
                    "files": {
                        name: fingerprint_bytes(path.read_bytes())
                        for name, path in files.items()
                    },
                },
                True,
            )
        )
    for profile_id, profile in manifest.presentations.items():
        selected.append(
            _asset(
                "presentation-profile",
                profile_id,
                manifest_source,
                "project",
                profile.version,
                profile.model_dump(mode="json"),
                True,
                depends_on=(
                    _asset_id("style-architecture", profile.style_architecture),
                ),
            )
        )
    for channel_id, channel in manifest.channels.items():
        selected.append(
            _asset(
                "target-channel",
                channel_id,
                manifest_source,
                "project",
                channel.version,
                channel.model_dump(mode="json"),
                True,
                depends_on=tuple(
                    _asset_id("presentation-profile", profile_id)
                    for profile_id in channel.presentations
                ),
            )
        )
    for export_id, export in manifest.exports.items():
        export_path = (project_root / export.source).resolve()
        selected.append(
            _asset(
                "project-export",
                export_id,
                export.source.as_posix(),
                "project",
                export.version,
                {
                    "kind": export.kind,
                    "media_type": export.media_type,
                    "fingerprint": fingerprint_bytes(export_path.read_bytes()),
                },
                True,
            )
        )
    identities = [asset.id for asset in selected]
    if len(set(identities)) != len(identities):
        duplicates = sorted(
            identity for identity in set(identities) if identities.count(identity) > 1
        )
        raise ValueError(f"duplicate Project Asset identities: {duplicates}")
    known = set(identities)
    dangling = {
        dependency
        for asset in selected
        for dependency in asset.depends_on
        if dependency not in known
    }
    if dangling:
        raise ValueError(f"Project Asset dependencies are unresolved: {sorted(dangling)}")
    reverse = {
        asset_id: tuple(
            sorted(asset.id for asset in selected if asset_id in asset.depends_on)
        )
        for asset_id in known
    }
    completed = tuple(
        sorted(
            (replace(asset, used_by=reverse[asset.id]) for asset in selected),
            key=lambda item: item.id,
        )
    )
    return AssetIndex(
        completed,
        fingerprint_value(
            [
                {
                    "id": asset.id,
                    "kind": asset.kind,
                    "source": asset.source,
                    "version": asset.version,
                    "fingerprint": asset.fingerprint,
                    "status": asset.status,
                    "depends_on": asset.depends_on,
                    "used_by": asset.used_by,
                }
                for asset in completed
            ]
        ),
    )


def _asset(
    kind: AssetKind,
    logical_id: str,
    source: str,
    provider: str,
    version: str,
    value: object,
    editable: bool,
    *,
    depends_on: tuple[str, ...] = (),
) -> ProjectAsset:
    return ProjectAsset(
        id=_asset_id(kind, logical_id),
        kind=kind,
        logical_id=logical_id,
        source=source,
        provider=provider,
        version=version,
        fingerprint=fingerprint_value(value),
        editable=editable,
        depends_on=depends_on,
    )


def _asset_id(kind: AssetKind, logical_id: str) -> str:
    return f"asset://{kind}/{logical_id}"


def _object_source(value: object, project_root: Path) -> str:
    try:
        path = Path(inspect.getsourcefile(value) or "").resolve()
        return path.relative_to(project_root).as_posix()
    except (OSError, TypeError, ValueError):
        return f"plugin:{getattr(value, '__module__', type(value).__module__)}"


def _object_editable(value: object, project_root: Path) -> bool:
    source = _object_source(value, project_root)
    return not source.startswith("plugin:")


def _callable_fingerprint(value: object | None) -> str:
    if value is None:
        return "unresolved"
    try:
        source = inspect.getsource(value)
    except (OSError, TypeError):
        source = repr(value)
    return fingerprint_value(
        {
            "module": getattr(value, "__module__", ""),
            "name": getattr(value, "__qualname__", repr(value)),
            "source": source,
        }
    )


def _policy_files(
    project_root: Path,
    manifest: ProjectManifest,
    plugin: DomainPlugin,
) -> tuple[Path, ...]:
    roots = [*plugin.policy_paths]
    if manifest.policy is not None:
        roots.extend(project_root / path for path in manifest.policy.paths)
        if manifest.policy.config is not None:
            roots.append(project_root / manifest.policy.config)
    files: set[Path] = set()
    for root in roots:
        selected = Path(root).resolve()
        if selected.is_file():
            files.add(selected)
        elif selected.is_dir():
            files.update(
                path.resolve()
                for path in selected.rglob("*")
                if path.is_file()
                and "__pycache__" not in path.parts
                and ".pytest_cache" not in path.parts
                and path.suffix != ".pyc"
            )
    return tuple(sorted(path for path in files if path.is_relative_to(project_root)))


def _template_source(
    reference: str,
    project_root: Path,
    template_dirs: tuple[Path, ...],
) -> str:
    for directory in (project_root, *template_dirs):
        candidate = (Path(directory).resolve() / reference).resolve()
        if candidate.is_file():
            try:
                return candidate.relative_to(project_root).as_posix()
            except ValueError:
                return str(candidate)
    return reference


def _project_file(project_root: Path, reference: Path) -> Path:
    candidate = (project_root / reference).resolve()
    if not candidate.is_relative_to(project_root):
        raise ValueError(f"Project Asset escapes project: {reference}")
    if not candidate.is_file():
        raise ValueError(f"Project Asset not found: {reference}")
    return candidate
