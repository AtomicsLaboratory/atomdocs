from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from atomdocs.incremental import (
    ArtifactStore,
    BuildArtifact,
    BuildNode,
    IncrementalExecutor,
    project_artifact_store,
)


def test_incremental_executor_persists_and_reuses_clean_artifacts(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    source = BuildArtifact.input("source:report", "source", {"text": "hello"})
    nodes = (
        BuildNode(
            key="parse:report",
            kind="parsed-source",
            producer="test.parser",
            producer_version="1",
            dependencies=(source.key,),
            action=lambda inputs: calls.append("parse")
            or {"words": inputs[source.key].payload["text"].split()},
        ),
        BuildNode(
            key="lint:report",
            kind="diagnostic-set",
            producer="test.linter",
            producer_version="1",
            dependencies=("parse:report",),
            action=lambda inputs: calls.append("lint")
            or {"word_count": len(inputs["parse:report"].payload["words"])},
        ),
    )

    first = IncrementalExecutor(ArtifactStore(tmp_path / "cache")).execute(
        nodes,
        inputs=(source,),
        targets=("lint:report",),
    )
    second = IncrementalExecutor(ArtifactStore(tmp_path / "cache")).execute(
        nodes,
        inputs=(source,),
        targets=("lint:report",),
    )

    assert first.executed == ("parse:report", "lint:report")
    assert second.executed == ()
    assert second.reused == ("parse:report", "lint:report")
    assert second.reasons == {
        "parse:report": "clean",
        "lint:report": "clean",
    }
    assert second.artifact("lint:report").payload == {"word_count": 1}
    assert calls == ["parse", "lint"]


def test_changed_input_invalidates_only_its_transitive_consumers(
    tmp_path: Path,
) -> None:
    calls: list[str] = []

    def nodes() -> tuple[BuildNode, ...]:
        return (
            BuildNode(
                "parse:a",
                "parsed-source",
                "test.parser",
                "1",
                ("source:a",),
                lambda values: calls.append("parse:a")
                or {"text": values["source:a"].payload},
            ),
            BuildNode(
                "parse:b",
                "parsed-source",
                "test.parser",
                "1",
                ("source:b",),
                lambda values: calls.append("parse:b")
                or {"text": values["source:b"].payload},
            ),
            BuildNode(
                "render:a",
                "target-document",
                "test.renderer",
                "1",
                ("parse:a",),
                lambda values: calls.append("render:a")
                or {"text": values["parse:a"].payload["text"]},
            ),
            BuildNode(
                "render:b",
                "target-document",
                "test.renderer",
                "1",
                ("parse:b",),
                lambda values: calls.append("render:b")
                or {"text": values["parse:b"].payload["text"]},
            ),
        )

    executor = IncrementalExecutor(ArtifactStore(tmp_path / "cache"))
    executor.execute(
        nodes(),
        inputs=(
            BuildArtifact.input("source:a", "source", "one"),
            BuildArtifact.input("source:b", "source", "stable"),
        ),
    )
    calls.clear()
    changed = executor.execute(
        nodes(),
        inputs=(
            BuildArtifact.input("source:a", "source", "two"),
            BuildArtifact.input("source:b", "source", "stable"),
        ),
    )

    assert changed.executed == ("parse:a", "render:a")
    assert changed.reused == ("parse:b", "render:b")
    assert changed.reasons["parse:a"] == "input-changed"
    assert changed.reasons["render:a"] == "input-changed"
    assert calls == ["parse:a", "render:a"]


def test_producer_configuration_volatile_and_corrupt_cache_are_dirty(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    store = ArtifactStore(tmp_path / "cache")
    source = BuildArtifact.input("source", "source", {"value": 1})

    def node(*, version: str = "1", configuration: int = 1, volatile: bool = False):
        return BuildNode(
            "node",
            "test-output",
            "test",
            version,
            ("source",),
            lambda _: calls.append("run") or {"configuration": configuration},
            configuration={"selected": configuration},
            volatile=volatile,
        )

    executor = IncrementalExecutor(store)
    first = executor.execute((node(),), inputs=(source,))
    producer = executor.execute((node(version="2"),), inputs=(source,))
    configuration = executor.execute(
        (node(version="2", configuration=2),), inputs=(source,)
    )
    volatile = executor.execute(
        (node(version="2", configuration=2, volatile=True),), inputs=(source,)
    )

    assert first.reasons["node"] == "new-node"
    assert producer.reasons["node"] == "producer-changed"
    assert configuration.reasons["node"] == "configuration-changed"
    assert volatile.reasons["node"] == "volatile"

    all_state = store.read_state()
    state = all_state["node"]
    state.pop("artifact", None)
    store.write_state(all_state)
    path = store._object_path(str(state["cache_key"]))
    path.write_text("{broken", encoding="utf-8")
    repaired = executor.execute(
        (node(version="2", configuration=2),), inputs=(source,)
    )
    assert repaired.reasons["node"] == "artifact-missing-or-corrupt"
    assert json.loads(path.read_text(encoding="utf-8"))["key"] == "node"


def test_incremental_graph_rejects_unknown_dependencies_and_cycles(
    tmp_path: Path,
) -> None:
    executor = IncrementalExecutor(ArtifactStore(tmp_path / "cache"))
    with pytest.raises(ValueError, match="dependency does not exist"):
        executor.execute(
            (BuildNode("a", "value", "test", "1", ("missing",), lambda _: {}),)
        )
    with pytest.raises(ValueError, match="contains a cycle"):
        executor.execute(
            (
                BuildNode("a", "value", "test", "1", ("b",), lambda _: {}),
                BuildNode("b", "value", "test", "1", ("a",), lambda _: {}),
            )
        )


def test_incremental_artifacts_require_deterministic_json(tmp_path: Path) -> None:
    executor = IncrementalExecutor(ArtifactStore(tmp_path / "cache"))
    with pytest.raises(ValueError, match="deterministic JSON"):
        executor.execute(
            (
                BuildNode(
                    "bad",
                    "value",
                    "test",
                    "1",
                    (),
                    lambda _: object(),
                ),
            )
        )


def test_candidate_state_is_isolated_while_cas_objects_are_shared(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = tmp_path / "live"
    candidate = tmp_path / "candidate"
    shared = live / ".atomdocs" / "cache" / "v1"
    monkeypatch.setenv("ATOMDOCS_CACHE_READ_ROOT", str(shared))
    monkeypatch.setenv("ATOMDOCS_CACHE_OBJECT_ROOT", str(shared))
    source = BuildArtifact.input("source", "source", {"value": 1})
    node = BuildNode(
        "node",
        "value",
        "test",
        "1",
        ("source",),
        lambda _: {"result": 1},
    )

    candidate_result = IncrementalExecutor(
        project_artifact_store(candidate, "test")
    ).execute((node,), inputs=(source,))

    assert candidate_result.executed == ("node",)
    assert (candidate / ".atomdocs/cache/v1/test/state.json").is_file()
    assert not (live / ".atomdocs/cache/v1/test/state.json").exists()
    live_result = IncrementalExecutor(project_artifact_store(live, "test")).execute(
        (node,), inputs=(source,)
    )
    assert live_result.executed == ()
    assert live_result.reused == ("node",)


def test_same_graph_workers_merge_updates_from_stale_views(
    tmp_path: Path,
) -> None:
    store = ArtifactStore(tmp_path / "cache")
    worker_a = {"node-a": {"cache_key": "a"}}
    worker_b = {"node-b": {"cache_key": "b"}}

    token_a, _ = store.begin_execution(
        graph_fingerprint="same-graph",
        active_node_keys=("node-a", "node-b"),
    )
    token_b, _ = store.begin_execution(
        graph_fingerprint="same-graph",
        active_node_keys=("node-a", "node-b"),
    )
    store.commit_execution(token_b, worker_b)
    store.commit_execution(token_a, worker_a)

    assert store.read_state() == {**worker_a, **worker_b}


def test_new_graph_prunes_removed_nodes_and_rejects_stale_worker_commit(
    tmp_path: Path,
) -> None:
    store = ArtifactStore(tmp_path / "cache")
    old_token, _ = store.begin_execution(
        graph_fingerprint="old-graph",
        active_node_keys=("kept", "removed-plugin-rule"),
    )
    store.commit_execution(
        old_token,
        {
            "kept": {"cache_key": "kept-old"},
            "removed-plugin-rule": {"cache_key": "removed"},
        },
    )

    new_token, previous = store.begin_execution(
        graph_fingerprint="new-graph",
        active_node_keys=("kept",),
    )
    store.commit_execution(new_token, {"kept": {"cache_key": "kept-new"}})
    store.commit_execution(
        old_token,
        {"removed-plugin-rule": {"cache_key": "stale-worker"}},
    )

    assert previous == {
        "kept": {"cache_key": "kept-old"},
        "removed-plugin-rule": {"cache_key": "removed"},
    }
    assert store.read_state() == {"kept": {"cache_key": "kept-new"}}


def test_cas_gc_removes_only_old_objects_unreferenced_by_all_state_roots(
    tmp_path: Path,
) -> None:
    shared_objects = tmp_path / "shared" / "objects"
    live = ArtifactStore(tmp_path / "live-state", object_root=shared_objects)
    candidate = ArtifactStore(
        tmp_path / "candidate-state",
        object_root=shared_objects,
    )
    source = BuildArtifact.input("source", "source", {"value": 1})

    live_result = IncrementalExecutor(live).execute(
        (
            BuildNode(
                "live-node",
                "value",
                "test",
                "1",
                ("source",),
                lambda _: {"owner": "live"},
            ),
        ),
        inputs=(source,),
    )
    candidate_result = IncrementalExecutor(candidate).execute(
        (
            BuildNode(
                "candidate-node",
                "value",
                "test",
                "1",
                ("source",),
                lambda _: {"owner": "candidate"},
            ),
        ),
        inputs=(source,),
    )
    orphan = BuildArtifact(
        key="orphan",
        kind="value",
        producer="test",
        producer_version="1",
        cache_key="sha256:" + "f" * 64,
        fingerprint=BuildArtifact.input("payload", "value", {}).fingerprint,
        payload={},
    )
    live.write(orphan)
    old = time.time() - 120
    for path in shared_objects.glob("[0-9a-f][0-9a-f]/*.json"):
        os.utime(path, (old, old))

    collection = live.garbage_collect(minimum_age_seconds=60)

    assert collection.removed == 1
    assert collection.reclaimed_bytes > 0
    assert live._object_path(orphan.cache_key).exists() is False
    assert live._object_path(live_result.artifact("live-node").cache_key).is_file()
    assert live._object_path(
        candidate_result.artifact("candidate-node").cache_key
    ).is_file()


def test_cas_gc_rejects_an_unsafe_age_window(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="at least 60 seconds"):
        ArtifactStore(tmp_path / "cache").garbage_collect(
            minimum_age_seconds=0,
        )
