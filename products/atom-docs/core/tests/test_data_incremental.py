from __future__ import annotations

from pydantic import BaseModel, Field

from atomdocs.data_incremental import materialize_records_incremental
from atomdocs.data_schema import describe_class
from atomdocs.ingestion import JsonRecord


class Item(BaseModel):
    value: int


def test_record_materialization_is_reused_and_invalidated_by_payload(tmp_path) -> None:
    classes = {"item": describe_class("item", Item)}

    def materialize(value: int):
        record = JsonRecord(id="record", class_id="item", payload={"value": value})
        return materialize_records_incremental(
            project_root=tmp_path,
            records={record.id: record},
            classes=classes,
            source_fingerprints={record.id: (("source", f"sha256:{value:064x}"),)},
            connector_runs={record.id: "extract"},
            domain_id="example",
        )

    first_objects, first_diagnostics, first_graph, first_execution = materialize(1)
    second_objects, second_diagnostics, second_graph, second_execution = materialize(1)
    changed_objects, changed_diagnostics, changed_graph, changed_execution = materialize(2)

    assert first_diagnostics == second_diagnostics == changed_diagnostics == ()
    assert first_objects["record"].value("value") == 1
    assert second_objects["record"].fingerprint == first_objects["record"].fingerprint
    assert changed_objects["record"].value("value") == 2
    assert first_graph == second_graph == changed_graph
    assert first_execution.executed == ("data-object:record", "data-object-graph")
    assert second_execution.reused == ("data-object:record", "data-object-graph")
    assert changed_execution.reasons["data-object:record"] == "input-changed"
    assert changed_execution.reasons["data-object-graph"] == "input-changed"


def test_record_nodes_in_the_same_connector_batch_invalidate_independently(
    tmp_path,
) -> None:
    classes = {"item": describe_class("item", Item)}

    def materialize(first: int, second: int):
        records = {
            "first": JsonRecord(
                id="first",
                class_id="item",
                payload={"value": first},
            ),
            "second": JsonRecord(
                id="second",
                class_id="item",
                payload={"value": second},
            ),
        }
        return materialize_records_incremental(
            project_root=tmp_path,
            records=records,
            classes=classes,
            source_fingerprints={
                "first": (("source:first", f"sha256:{first:064x}"),),
                "second": (("source:second", f"sha256:{second:064x}"),),
            },
            connector_runs={"first": "shared", "second": "shared"},
            domain_id="example",
        )

    materialize(1, 2)
    objects, diagnostics, graph, changed = materialize(3, 2)

    assert diagnostics == ()
    assert objects["first"].value("value") == 3
    assert objects["second"].value("value") == 2
    assert graph.node_ids == ("first", "second")
    assert changed.executed == ("data-object:first", "data-object-graph")
    assert changed.reused == ("data-object:second",)


def test_object_graph_is_cached_with_reference_diagnostics(tmp_path) -> None:
    class RelatedItem(BaseModel):
        value: int
        related: str = Field(
            json_schema_extra={
                "atomdocs_relation": "reference",
                "atomdocs_target_class": "item",
            }
        )

    classes = {"item": describe_class("item", RelatedItem)}
    record = JsonRecord(
        id="first",
        class_id="item",
        payload={"value": 1, "related": "missing"},
    )

    result = materialize_records_incremental(
        project_root=tmp_path,
        records={record.id: record},
        classes=classes,
        source_fingerprints={record.id: ()},
        connector_runs={record.id: "shared"},
        domain_id="example",
    )

    _, diagnostics, graph, execution = result
    assert diagnostics[0].code == "QG-DATA-REFERENCE"
    assert graph.node_ids == ("first",)
    assert graph.relations == ()
    assert execution.artifact("data-object-graph").kind == "object-graph"
