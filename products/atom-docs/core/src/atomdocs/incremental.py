"""Deterministic, filesystem-backed incremental execution for compiler nodes."""

from __future__ import annotations

import fcntl
import inspect
import json
import os
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from atomdocs.fingerprints import fingerprint_value

ARTIFACT_SCHEMA_VERSION = "1"
STORE_SCHEMA_VERSION = "2"
LEASE_SCHEMA_VERSION = "1"
MINIMUM_GC_AGE_SECONDS = 60.0


def implementation_fingerprint(value: object) -> str:
    """Fingerprint executable semantics used by an incremental compiler node."""

    try:
        source = inspect.getsource(value)
    except (OSError, TypeError):
        source = repr(value)
    return fingerprint_value(
        {
            "module": getattr(value, "__module__", type(value).__module__),
            "name": getattr(value, "__qualname__", type(value).__qualname__),
            "source": source,
        }
    )


@dataclass(frozen=True, slots=True)
class BuildArtifact:
    """One immutable, content-addressed compiler intermediate."""

    key: str
    kind: str
    producer: str
    producer_version: str
    cache_key: str
    fingerprint: str
    payload: Any
    dependencies: tuple[tuple[str, str], ...] = ()
    schema_version: str = ARTIFACT_SCHEMA_VERSION

    @classmethod
    def input(
        cls,
        key: str,
        kind: str,
        payload: Any,
        *,
        fingerprint: str | None = None,
    ) -> "BuildArtifact":
        normalized = _json_value(payload)
        selected_fingerprint = fingerprint or fingerprint_value(normalized)
        return cls(
            key=key,
            kind=kind,
            producer="atomdocs.input",
            producer_version="1",
            cache_key=fingerprint_value(
                {
                    "key": key,
                    "kind": kind,
                    "fingerprint": selected_fingerprint,
                }
            ),
            fingerprint=selected_fingerprint,
            payload=normalized,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "key": self.key,
            "kind": self.kind,
            "producer": self.producer,
            "producer_version": self.producer_version,
            "cache_key": self.cache_key,
            "fingerprint": self.fingerprint,
            "dependencies": [
                {"key": key, "fingerprint": fingerprint}
                for key, fingerprint in self.dependencies
            ],
            "payload": self.payload,
        }

    @classmethod
    def from_dict(cls, document: dict[str, Any]) -> "BuildArtifact":
        if document.get("schema_version") != ARTIFACT_SCHEMA_VERSION:
            raise ValueError("unsupported incremental Artifact schema")
        dependencies = document.get("dependencies")
        if not isinstance(dependencies, list):
            raise ValueError("incremental Artifact dependencies must be a list")
        artifact = cls(
            key=_required_text(document, "key"),
            kind=_required_text(document, "kind"),
            producer=_required_text(document, "producer"),
            producer_version=_required_text(document, "producer_version"),
            cache_key=_required_fingerprint(document, "cache_key"),
            fingerprint=_required_fingerprint(document, "fingerprint"),
            dependencies=tuple(
                (
                    _required_text(item, "key"),
                    _required_fingerprint(item, "fingerprint"),
                )
                for item in dependencies
                if isinstance(item, dict)
            ),
            payload=_json_value(document.get("payload")),
        )
        if len(artifact.dependencies) != len(dependencies):
            raise ValueError("incremental Artifact dependency is invalid")
        if fingerprint_value(artifact.payload) != artifact.fingerprint:
            raise ValueError("incremental Artifact payload fingerprint is invalid")
        return artifact


NodeAction = Callable[[dict[str, BuildArtifact]], Any]


@dataclass(frozen=True, slots=True)
class BuildNode:
    """A pure compiler operation with explicit inputs and versioned semantics."""

    key: str
    kind: str
    producer: str
    producer_version: str
    dependencies: tuple[str, ...]
    action: NodeAction
    configuration: Any = field(default_factory=dict)
    volatile: bool = False

    def __post_init__(self) -> None:
        for label, value in (
            ("key", self.key),
            ("kind", self.kind),
            ("producer", self.producer),
            ("producer_version", self.producer_version),
        ):
            if not value.strip():
                raise ValueError(f"Build Node {label} must not be empty")
        if len(set(self.dependencies)) != len(self.dependencies):
            raise ValueError(f"Build Node {self.key!r} dependencies must be unique")
        if self.key in self.dependencies:
            raise ValueError(f"Build Node {self.key!r} cannot depend on itself")
        if not callable(self.action):
            raise ValueError(f"Build Node {self.key!r} action must be callable")
        _json_value(self.configuration)


@dataclass(frozen=True, slots=True)
class IncrementalExecution:
    """Artifacts and scheduling evidence from one graph execution."""

    artifacts: dict[str, BuildArtifact]
    executed: tuple[str, ...]
    reused: tuple[str, ...]
    reasons: dict[str, str]

    def artifact(self, key: str) -> BuildArtifact:
        try:
            return self.artifacts[key]
        except KeyError as exc:
            raise KeyError(key) from exc


@dataclass(frozen=True, slots=True)
class IncrementalStateToken:
    """Identity of one declared compiler graph generation."""

    generation: int
    graph_fingerprint: str
    active_node_keys: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class GarbageCollection:
    """Evidence from one conservative CAS garbage-collection pass."""

    scanned: int
    removed: int
    reclaimed_bytes: int


class ArtifactStore:
    """Rebuildable local CAS for compiler intermediates and active node state."""

    def __init__(
        self,
        root: str | Path,
        *,
        object_root: str | Path | None = None,
        read_roots: Iterable[str | Path] = (),
    ) -> None:
        self.root = Path(root).resolve()
        self.objects = (
            Path(object_root).resolve()
            if object_root is not None
            else self.root / "objects"
        )
        self.read_objects = tuple(
            Path(item).resolve() for item in read_roots
        )
        self.state_path = self.root / "state.json"
        self.state_lock_path = self.root / "state.lock"
        self.object_lock_path = self.objects.parent / "gc.lock"
        self.lease_path = (
            self.objects.parent
            / "leases"
            / f"{fingerprint_value(str(self.root)).removeprefix('sha256:')}.json"
        )

    def read(self, key: str, cache_key: str) -> BuildArtifact | None:
        for object_root in (self.objects, *self.read_objects):
            path = self._object_path(cache_key, object_root)
            if not path.is_file():
                continue
            try:
                document = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(document, dict):
                    continue
                artifact = BuildArtifact.from_dict(document)
            except (OSError, ValueError, json.JSONDecodeError):
                continue
            if artifact.key == key and artifact.cache_key == cache_key:
                return artifact
        return None

    def write(self, artifact: BuildArtifact) -> None:
        _atomic_json(
            self._object_path(artifact.cache_key, self.objects),
            artifact.as_dict(),
        )

    def read_state(self) -> dict[str, dict[str, Any]]:
        return self._read_state_document()["nodes"]

    def _read_state_document(self) -> dict[str, Any]:
        if not self.state_path.is_file():
            return _empty_state_document()
        try:
            document = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return _empty_state_document()
        if not isinstance(document, dict):
            return _empty_state_document()
        if document.get("schema_version") != STORE_SCHEMA_VERSION:
            return _empty_state_document()
        nodes = document.get("nodes")
        if not isinstance(nodes, dict):
            return _empty_state_document()
        active_node_keys = document.get("active_node_keys")
        if not isinstance(active_node_keys, list):
            return _empty_state_document()
        generation = document.get("generation")
        graph_fingerprint = document.get("graph_fingerprint")
        if (
            not isinstance(generation, int)
            or generation < 0
            or not isinstance(graph_fingerprint, str)
        ):
            return _empty_state_document()
        selected_nodes = {
            str(key): dict(value)
            for key, value in nodes.items()
            if isinstance(value, dict) and str(key) in active_node_keys
        }
        return {
            "schema_version": STORE_SCHEMA_VERSION,
            "generation": generation,
            "graph_fingerprint": graph_fingerprint,
            "active_node_keys": sorted({str(key) for key in active_node_keys}),
            "nodes": selected_nodes,
        }

    def write_state(
        self,
        nodes: dict[str, dict[str, Any]],
        *,
        generation: int | None = None,
        graph_fingerprint: str | None = None,
        active_node_keys: Iterable[str] | None = None,
    ) -> None:
        existing = self._read_state_document()
        selected_keys = tuple(
            sorted(active_node_keys if active_node_keys is not None else nodes)
        )
        _atomic_json(
            self.state_path,
            {
                "schema_version": STORE_SCHEMA_VERSION,
                "generation": (
                    generation
                    if generation is not None
                    else int(existing["generation"])
                ),
                "graph_fingerprint": (
                    graph_fingerprint
                    if graph_fingerprint is not None
                    else str(existing["graph_fingerprint"])
                ),
                "active_node_keys": list(selected_keys),
                "nodes": {
                    key: dict(nodes[key])
                    for key in selected_keys
                    if key in nodes
                },
            },
        )
        self._register_state_root()

    def begin_execution(
        self,
        *,
        graph_fingerprint: str,
        active_node_keys: Iterable[str],
    ) -> tuple[IncrementalStateToken, dict[str, dict[str, Any]]]:
        """Declare the active graph and prune nodes absent from the new catalog."""

        selected_keys = tuple(sorted(set(active_node_keys)))
        self.state_lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self.state_lock_path.open("a+", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            previous = self._read_state_document()
            generation = int(previous["generation"]) + 1
            retained = {
                key: value
                for key, value in previous["nodes"].items()
                if key in selected_keys
            }
            self.write_state(
                retained,
                generation=generation,
                graph_fingerprint=graph_fingerprint,
                active_node_keys=selected_keys,
            )
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        return (
            IncrementalStateToken(
                generation=generation,
                graph_fingerprint=graph_fingerprint,
                active_node_keys=selected_keys,
            ),
            dict(previous["nodes"]),
        )

    def commit_execution(
        self,
        token: IncrementalStateToken,
        nodes: dict[str, dict[str, Any]],
    ) -> None:
        """Merge same-graph workers and reject results from superseded graphs."""

        self.state_lock_path.parent.mkdir(parents=True, exist_ok=True)
        with self.state_lock_path.open("a+", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            latest = self._read_state_document()
            if latest["graph_fingerprint"] == token.graph_fingerprint:
                active_keys = tuple(latest["active_node_keys"])
                merged = dict(latest["nodes"])
                merged.update(
                    {
                        key: dict(value)
                        for key, value in nodes.items()
                        if key in active_keys
                    }
                )
                self.write_state(
                    merged,
                    generation=int(latest["generation"]),
                    graph_fingerprint=token.graph_fingerprint,
                    active_node_keys=active_keys,
                )
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def garbage_collect(
        self,
        *,
        minimum_age_seconds: float = 24 * 60 * 60,
    ) -> GarbageCollection:
        """Remove old unreferenced CAS objects while respecting shared state roots."""

        if minimum_age_seconds < MINIMUM_GC_AGE_SECONDS:
            raise ValueError(
                "incremental CAS minimum GC age must be at least "
                f"{MINIMUM_GC_AGE_SECONDS:g} seconds"
            )
        self._register_state_root()
        self.object_lock_path.parent.mkdir(parents=True, exist_ok=True)
        scanned = 0
        removed = 0
        reclaimed_bytes = 0
        with self.object_lock_path.open("a+", encoding="utf-8") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            live_cache_keys = self._live_cache_keys()
            cutoff = time.time() - minimum_age_seconds
            if self.objects.is_dir():
                for path in self.objects.glob("[0-9a-f][0-9a-f]/*.json"):
                    scanned += 1
                    cache_key = f"sha256:{path.stem}"
                    try:
                        stat = path.stat()
                    except OSError:
                        continue
                    if cache_key in live_cache_keys or stat.st_mtime > cutoff:
                        continue
                    try:
                        path.unlink()
                    except OSError:
                        continue
                    removed += 1
                    reclaimed_bytes += stat.st_size
                for directory in self.objects.glob("[0-9a-f][0-9a-f]"):
                    try:
                        directory.rmdir()
                    except OSError:
                        pass
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
        return GarbageCollection(scanned, removed, reclaimed_bytes)

    def _register_state_root(self) -> None:
        _atomic_json(
            self.lease_path,
            {
                "schema_version": LEASE_SCHEMA_VERSION,
                "state_root": str(self.root),
            },
        )

    def _live_cache_keys(self) -> set[str]:
        live: set[str] = set()
        leases = self.objects.parent / "leases"
        if not leases.is_dir():
            return live
        for path in leases.glob("*.json"):
            try:
                lease = json.loads(path.read_text(encoding="utf-8"))
                if (
                    not isinstance(lease, dict)
                    or lease.get("schema_version") != LEASE_SCHEMA_VERSION
                    or not isinstance(lease.get("state_root"), str)
                ):
                    continue
                state = ArtifactStore(
                    str(lease["state_root"]),
                    object_root=self.objects,
                )._read_state_document()
            except (OSError, ValueError, json.JSONDecodeError):
                continue
            live.update(
                str(value["cache_key"])
                for value in state["nodes"].values()
                if isinstance(value.get("cache_key"), str)
            )
        return live

    def _object_path(
        self,
        cache_key: str,
        object_root: Path | None = None,
    ) -> Path:
        digest = cache_key.removeprefix("sha256:")
        if len(digest) != 64 or any(
            character not in "0123456789abcdef" for character in digest
        ):
            raise ValueError("incremental cache key must use sha256")
        return (object_root or self.objects) / digest[:2] / f"{digest}.json"


def project_artifact_store(project_root: str | Path, namespace: str) -> ArtifactStore:
    """Resolve isolated state plus optional shared CAS roots for a build worker."""

    project = Path(project_root).resolve()
    local = project / ".atomdocs" / "cache" / "v1" / namespace
    shared_value = os.environ.get("ATOMDOCS_CACHE_OBJECT_ROOT")
    read_value = os.environ.get("ATOMDOCS_CACHE_READ_ROOT")
    shared = (
        Path(shared_value).resolve() / namespace / "objects"
        if shared_value
        else None
    )
    read_roots = (
        (Path(read_value).resolve() / namespace / "objects",)
        if read_value
        else ()
    )
    return ArtifactStore(
        local,
        object_root=shared,
        read_roots=read_roots,
    )


class IncrementalExecutor:
    """Execute only dirty nodes and hydrate clean outputs from the local CAS."""

    def __init__(self, store: ArtifactStore) -> None:
        self.store = store

    def execute(
        self,
        nodes: Iterable[BuildNode],
        *,
        inputs: Iterable[BuildArtifact] = (),
        targets: Iterable[str] | None = None,
    ) -> IncrementalExecution:
        node_map = _unique_nodes(nodes)
        artifacts = _unique_artifacts(inputs)
        overlap = set(node_map) & set(artifacts)
        if overlap:
            raise ValueError(
                f"incremental graph keys are both inputs and nodes: {sorted(overlap)}"
            )
        order = _execution_order(node_map, set(artifacts), targets)
        graph_fingerprint = _graph_fingerprint(node_map)
        state_token, previous = self.store.begin_execution(
            graph_fingerprint=graph_fingerprint,
            active_node_keys=node_map,
        )
        current: dict[str, dict[str, Any]] = {}
        executed: list[str] = []
        reused: list[str] = []
        reasons: dict[str, str] = {}

        for key in order:
            node = node_map[key]
            dependencies = {name: artifacts[name] for name in node.dependencies}
            dependency_fingerprints = tuple(
                (name, artifact.fingerprint)
                for name, artifact in dependencies.items()
            )
            configuration_fingerprint = fingerprint_value(
                _json_value(node.configuration)
            )
            action_fingerprint = implementation_fingerprint(node.action)
            cache_key = fingerprint_value(
                {
                    "artifact_schema_version": ARTIFACT_SCHEMA_VERSION,
                    "key": node.key,
                    "kind": node.kind,
                    "producer": node.producer,
                    "producer_version": node.producer_version,
                    "implementation_fingerprint": action_fingerprint,
                    "configuration_fingerprint": configuration_fingerprint,
                    "dependencies": dependency_fingerprints,
                }
            )
            prior = previous.get(key)
            cached = None if node.volatile else self.store.read(key, cache_key)
            if cached is not None:
                artifact = cached
                reused.append(key)
                reasons[key] = (
                    "clean"
                    if isinstance(prior, dict)
                    and prior.get("cache_key") == cache_key
                    else "reused-prior-output"
                )
            else:
                reasons[key] = _dirty_reason(
                    node,
                    prior,
                    configuration_fingerprint,
                    action_fingerprint,
                    dependency_fingerprints,
                )
                payload = _json_value(node.action(dependencies))
                artifact = BuildArtifact(
                    key=node.key,
                    kind=node.kind,
                    producer=node.producer,
                    producer_version=node.producer_version,
                    cache_key=cache_key,
                    fingerprint=fingerprint_value(payload),
                    payload=payload,
                    dependencies=dependency_fingerprints,
                )
                if not node.volatile:
                    self.store.write(artifact)
                executed.append(key)
            artifacts[key] = artifact
            current[key] = {
                "cache_key": cache_key,
                "artifact_fingerprint": artifact.fingerprint,
                "kind": node.kind,
                "producer": node.producer,
                "producer_version": node.producer_version,
                "implementation_fingerprint": action_fingerprint,
                "configuration_fingerprint": configuration_fingerprint,
                "dependencies": [
                    {"key": name, "fingerprint": fingerprint}
                    for name, fingerprint in dependency_fingerprints
                ],
                "volatile": node.volatile,
            }
        self.store.commit_execution(state_token, current)
        return IncrementalExecution(
            artifacts=dict(artifacts),
            executed=tuple(executed),
            reused=tuple(reused),
            reasons=reasons,
        )


def _unique_nodes(nodes: Iterable[BuildNode]) -> dict[str, BuildNode]:
    selected: dict[str, BuildNode] = {}
    for node in nodes:
        if node.key in selected:
            raise ValueError(f"duplicate Build Node key: {node.key}")
        selected[node.key] = node
    return selected


def _unique_artifacts(artifacts: Iterable[BuildArtifact]) -> dict[str, BuildArtifact]:
    selected: dict[str, BuildArtifact] = {}
    for artifact in artifacts:
        if artifact.key in selected:
            raise ValueError(f"duplicate input Artifact key: {artifact.key}")
        selected[artifact.key] = artifact
    return selected


def _execution_order(
    nodes: dict[str, BuildNode],
    input_keys: set[str],
    targets: Iterable[str] | None,
) -> tuple[str, ...]:
    selected_targets = tuple(targets) if targets is not None else tuple(nodes)
    unknown_targets = set(selected_targets) - set(nodes) - input_keys
    if unknown_targets:
        raise ValueError(f"unknown incremental targets: {sorted(unknown_targets)}")
    visiting: list[str] = []
    visited: set[str] = set()
    ordered: list[str] = []

    def visit(key: str) -> None:
        if key in input_keys or key in visited:
            return
        if key in visiting:
            start = visiting.index(key)
            raise ValueError(
                "incremental Build Graph contains a cycle: "
                + " -> ".join([*visiting[start:], key])
            )
        node = nodes.get(key)
        if node is None:
            raise ValueError(f"incremental dependency does not exist: {key}")
        visiting.append(key)
        for dependency in node.dependencies:
            visit(dependency)
        visiting.pop()
        visited.add(key)
        ordered.append(key)

    for target in selected_targets:
        visit(target)
    return tuple(ordered)


def _dirty_reason(
    node: BuildNode,
    prior: dict[str, Any] | None,
    configuration_fingerprint: str,
    action_fingerprint: str,
    dependencies: tuple[tuple[str, str], ...],
) -> str:
    if node.volatile:
        return "volatile"
    if prior is None:
        return "new-node"
    if (
        prior.get("producer") != node.producer
        or prior.get("producer_version") != node.producer_version
    ):
        return "producer-changed"
    if prior.get("implementation_fingerprint") != action_fingerprint:
        return "implementation-changed"
    if prior.get("configuration_fingerprint") != configuration_fingerprint:
        return "configuration-changed"
    previous_dependencies = tuple(
        (str(item.get("key")), str(item.get("fingerprint")))
        for item in prior.get("dependencies", [])
        if isinstance(item, dict)
    )
    if previous_dependencies != dependencies:
        return "input-changed"
    return "artifact-missing-or-corrupt"


def _graph_fingerprint(nodes: dict[str, BuildNode]) -> str:
    return fingerprint_value(
        [
            {
                "key": node.key,
                "kind": node.kind,
                "producer": node.producer,
                "producer_version": node.producer_version,
                "dependencies": node.dependencies,
                "configuration": _json_value(node.configuration),
                "implementation_fingerprint": implementation_fingerprint(node.action),
                "volatile": node.volatile,
            }
            for node in sorted(nodes.values(), key=lambda value: value.key)
        ]
    )


def _empty_state_document() -> dict[str, Any]:
    return {
        "schema_version": STORE_SCHEMA_VERSION,
        "generation": 0,
        "graph_fingerprint": "",
        "active_node_keys": [],
        "nodes": {},
    }


def _required_text(document: dict[str, Any], key: str) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"incremental Artifact {key} must be non-empty text")
    return value


def _required_fingerprint(document: dict[str, Any], key: str) -> str:
    value = _required_text(document, key)
    digest = value.removeprefix("sha256:")
    if len(digest) != 64 or any(
        character not in "0123456789abcdef" for character in digest
    ):
        raise ValueError(f"incremental Artifact {key} must use sha256")
    return value


def _json_value(value: Any) -> Any:
    try:
        return json.loads(
            json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("incremental Artifact values must be deterministic JSON") from exc


def _atomic_json(path: Path, document: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(document, stream, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
