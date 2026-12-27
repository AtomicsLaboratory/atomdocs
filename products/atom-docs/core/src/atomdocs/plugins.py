"""Small local/plugin boundary for domain specialization."""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import sys
from contextlib import contextmanager
from dataclasses import InitVar, dataclass, field
from importlib.metadata import entry_points
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Iterable, Iterator

from pydantic import BaseModel

from atomdocs.analysis import AnalysisRule
from atomdocs.errors import PluginError
from atomdocs.generation import ContentGenerator
from atomdocs.material_projection import MaterialProjector
from atomdocs.ingestion import (
    ConnectorInput,
    SourceReader,
    VirtualSourceRequest,
)

DatasetConnector = Callable[[ConnectorInput], Iterable[dict[str, Any]]]
VirtualSourceAdapter = Callable[[VirtualSourceRequest], SourceReader]


@dataclass(frozen=True, slots=True)
class DomainDefinition:
    """A semantic domain exposed by a Domain Plugin.

    ``DomainPlugin.id`` identifies the plugin package. A ``DomainDefinition``
    classifies Classes into a business semantic space; it is not derived from
    the plugin id, Dataset id, or Python source directory.
    """

    id: str
    label: str
    description: str = ""

    def validate(self) -> "DomainDefinition":
        if not self.id.strip():
            raise PluginError("domain id must not be empty")
        if not self.label.strip():
            raise PluginError(f"domain {self.id!r} label must not be empty")
        return self


@dataclass(frozen=True, slots=True)
class DomainPlugin:
    """Domain-owned Connectors, Classes, Template sources and Policies.

    A plugin may live in an installed Python distribution or directly in the
    local project as ``domain.py``. AtomDocs never persists a plugin registry.

    ``domains`` and ``model_domains`` are compatibility constructor fields.
    ``font_files`` is retained as a constructor-only compatibility input so
    frozen Releases authored before fonts moved to Renderer Profiles can still
    load; Core neither stores nor consumes it.
    New multi-domain plugins must map every Class to exactly one declared
    semantic Domain.
    """

    id: str
    models: dict[str, type[BaseModel]]
    domains: dict[str, DomainDefinition] = field(default_factory=dict)
    model_domains: dict[str, str] = field(default_factory=dict)
    model_labels: dict[str, str] = field(default_factory=dict)
    template_dirs: tuple[Path, ...] = ()
    policy_paths: tuple[Path, ...] = ()
    connectors: dict[str, DatasetConnector] = field(default_factory=dict)
    connector_dependencies: dict[str, tuple[Path, ...]] = field(default_factory=dict)
    source_adapters: dict[str, VirtualSourceAdapter] = field(
        default_factory=dict
    )
    material_projectors: dict[str, MaterialProjector] = field(default_factory=dict)
    generators: dict[str, ContentGenerator] = field(default_factory=dict)
    analysis_rules: tuple[AnalysisRule, ...] = ()
    font_files: InitVar[tuple[Path, ...]] = ()

    def __post_init__(self, font_files: tuple[Path, ...]) -> None:
        # Compatibility input only. Renderer Profiles own all active font
        # resolution, validation and embedding.
        del font_files

    @property
    def classes(self) -> dict[str, type[BaseModel]]:
        """Canonical Class catalog (``models`` remains a constructor alias)."""

        return self.models

    @property
    def class_domains(self) -> dict[str, str]:
        return self.model_domains

    @property
    def class_labels(self) -> dict[str, str]:
        return self.model_labels

    def validate(self) -> "DomainPlugin":
        if not self.id.strip():
            raise PluginError("domain plugin id must not be empty")
        for model_id, model in self.models.items():
            if not model_id.strip():
                raise PluginError("model ids must not be empty")
            if not isinstance(model, type) or not issubclass(model, BaseModel):
                raise PluginError(f"model {model_id!r} is not a Pydantic BaseModel")
        for domain_id, domain in self.domains.items():
            if not isinstance(domain, DomainDefinition):
                raise PluginError(
                    f"domain {domain_id!r} is not a DomainDefinition"
                )
            domain.validate()
            if domain_id != domain.id:
                raise PluginError(
                    f"domain catalog key {domain_id!r} does not match "
                    f"DomainDefinition.id {domain.id!r}"
                )
        if self.domains:
            model_ids = set(self.models)
            mapped_model_ids = set(self.model_domains)
            missing = sorted(model_ids - mapped_model_ids)
            unknown = sorted(mapped_model_ids - model_ids)
            if missing:
                raise PluginError(
                    f"domain plugin {self.id!r} does not classify Classes: "
                    f"{', '.join(missing)}"
                )
            if unknown:
                raise PluginError(
                    f"domain plugin {self.id!r} classifies unknown Classes: "
                    f"{', '.join(unknown)}"
                )
            unknown_domains = sorted(
                set(self.model_domains.values()) - set(self.domains)
            )
            if unknown_domains:
                raise PluginError(
                    f"domain plugin {self.id!r} references unknown Domains: "
                    f"{', '.join(unknown_domains)}"
                )
        elif self.model_domains:
            raise PluginError(
                f"domain plugin {self.id!r} defines model_domains without domains"
            )
        unknown_labels = sorted(set(self.model_labels) - set(self.models))
        if unknown_labels:
            raise PluginError(
                f"domain plugin {self.id!r} labels unknown Classes: "
                f"{', '.join(unknown_labels)}"
            )
        empty_labels = sorted(
            model_id
            for model_id, label in self.model_labels.items()
            if not label.strip()
        )
        if empty_labels:
            raise PluginError(
                f"domain plugin {self.id!r} has empty Class labels: "
                f"{', '.join(empty_labels)}"
            )
        for connector_id, connector in self.connectors.items():
            if not connector_id.strip():
                raise PluginError("connector ids must not be empty")
            if not callable(connector):
                raise PluginError(f"connector {connector_id!r} is not callable")
        for connector_id, paths in self.connector_dependencies.items():
            if connector_id not in self.connectors:
                raise PluginError(f"unknown connector dependency owner {connector_id!r}")
            for path in paths:
                if not isinstance(path, Path) or not path.is_file():
                    raise PluginError(f"connector dependency is not a file: {path}")
        for adapter_id, adapter in self.source_adapters.items():
            if not adapter_id.strip():
                raise PluginError("source adapter ids must not be empty")
            if not callable(adapter):
                raise PluginError(f"source adapter {adapter_id!r} is not callable")
        for projector_id, projector in self.material_projectors.items():
            if not projector_id.strip() or not callable(projector):
                raise PluginError(f"invalid material projector {projector_id!r}")
        for generator_id, generator in self.generators.items():
            if not generator_id.strip():
                raise PluginError("generator ids must not be empty")
            if not callable(generator):
                raise PluginError(f"generator {generator_id!r} is not callable")
        analysis_ids = [rule.id for rule in self.analysis_rules]
        if len(set(analysis_ids)) != len(analysis_ids):
            raise PluginError(
                f"domain plugin {self.id!r} has duplicate Analysis Rule ids"
            )
        for rule in self.analysis_rules:
            if not isinstance(rule, AnalysisRule):
                raise PluginError(
                    f"domain plugin {self.id!r} Analysis Rule is invalid"
                )
            if rule.kind != "lint":
                raise PluginError(
                    "Domain Plugins may provide Lint rules but cannot define "
                    "compiler safety rules"
                )
        return self

    def domain_definitions(self) -> tuple[DomainDefinition, ...]:
        """Return explicit Domains or the legacy single-plugin fallback."""

        if self.domains:
            return tuple(self.domains.values())
        return (DomainDefinition(id=self.id, label=self.id),)

    def domain_for_class(self, class_id: str) -> str:
        """Resolve the semantic Domain for a Class."""

        if class_id not in self.classes:
            raise PluginError(
                f"domain plugin {self.id!r} provides no Class {class_id!r}"
            )
        return self.class_domains.get(class_id, self.id)

    def label_for_class(self, class_id: str) -> str:
        """Return the authored Table label, falling back to the class name."""

        class_type = self.classes.get(class_id)
        if class_type is None:
            raise PluginError(
                f"domain plugin {self.id!r} provides no Class {class_id!r}"
            )
        return self.class_labels.get(class_id, class_type.__name__)

    def domain_for_model(self, model_id: str) -> str:
        """Compatibility spelling for ``domain_for_class``."""

        return self.domain_for_class(model_id)

    def label_for_model(self, model_id: str) -> str:
        """Compatibility spelling for ``label_for_class``."""

        return self.label_for_class(model_id)


def load_domain(reference: str, project_root: Path) -> DomainPlugin:
    """Resolve ``file.py:attribute``, ``module:attribute`` or an entry point."""

    if ":" in reference:
        module_ref, attribute = reference.rsplit(":", 1)
        module = _load_module(module_ref, project_root)
        try:
            candidate = getattr(module, attribute)
        except AttributeError as exc:
            raise PluginError(
                f"domain plugin attribute not found: {reference}"
            ) from exc
        plugin = (
            candidate()
            if callable(candidate) and not isinstance(candidate, DomainPlugin)
            else candidate
        )
        if not isinstance(plugin, DomainPlugin):
            raise PluginError(f"{reference} did not resolve to DomainPlugin")
        return plugin.validate()

    matches = [
        item for item in entry_points(group="atomdocs.domains") if item.name == reference
    ]
    if len(matches) != 1:
        raise PluginError(
            f"expected one atomdocs.domains entry point named {reference!r}, got {len(matches)}"
        )
    candidate = matches[0].load()
    plugin = (
        candidate()
        if callable(candidate) and not isinstance(candidate, DomainPlugin)
        else candidate
    )
    if not isinstance(plugin, DomainPlugin):
        raise PluginError(f"entry point {reference!r} did not provide DomainPlugin")
    return plugin.validate()


def _load_module(reference: str, project_root: Path) -> ModuleType:
    if reference.endswith(".py") or reference.startswith("."):
        path = (project_root / reference).resolve()
        if not path.is_file():
            raise PluginError(f"local domain plugin not found: {path}")
        digest = hashlib.sha256(str(path).encode()).hexdigest()[:12]
        module_name = f"_atomdocs_local_domain_{digest}"
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise PluginError(f"cannot import local domain plugin: {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        with _prepend_sys_path(path.parent):
            spec.loader.exec_module(module)
        return module

    with _prepend_sys_path(project_root):
        try:
            return importlib.import_module(reference)
        except ImportError as exc:
            raise PluginError(
                f"cannot import domain plugin module {reference!r}: {exc}"
            ) from exc


@contextmanager
def _prepend_sys_path(path: Path) -> Iterator[None]:
    value = str(path)
    sys.path.insert(0, value)
    try:
        yield
    finally:
        try:
            sys.path.remove(value)
        except ValueError:
            pass
