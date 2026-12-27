from __future__ import annotations

from atomdocs.ingestion import ConnectorRun, Dataset, JsonRecord, JsonRecordSequence
from atomdocs.ingestion_incremental import run_connector_incremental


def test_connector_output_is_reused_until_configuration_changes(tmp_path) -> None:
    calls = 0
    dataset = Dataset("inputs", ())

    def connector(_input):
        return ()

    def execute() -> ConnectorRun:
        nonlocal calls
        calls += 1
        sequence = JsonRecordSequence.create(
            "extract-inputs",
            (JsonRecord(id="record", class_id="item", payload={"value": calls}),),
        )
        return ConnectorRun(
            id="extract-inputs",
            dataset_id=dataset.id,
            handler="extract",
            sequence=sequence,
        )

    first, first_execution = run_connector_incremental(
        project_root=tmp_path,
        connector_id="extract-inputs",
        dataset=dataset,
        handler="extract",
        connector=connector,
        configuration={"mode": "strict"},
        run=execute,
    )
    second, second_execution = run_connector_incremental(
        project_root=tmp_path,
        connector_id="extract-inputs",
        dataset=dataset,
        handler="extract",
        connector=connector,
        configuration={"mode": "strict"},
        run=execute,
    )

    assert calls == 1
    assert first.sequence.fingerprint == second.sequence.fingerprint
    assert first_execution.executed == ("connector-run:extract-inputs",)
    assert second_execution.reused == ("connector-run:extract-inputs",)

    changed, changed_execution = run_connector_incremental(
        project_root=tmp_path,
        connector_id="extract-inputs",
        dataset=dataset,
        handler="extract",
        connector=connector,
        configuration={"mode": "permissive"},
        run=execute,
    )

    assert calls == 2
    assert changed.sequence.records[0].payload == {"value": 2}
    assert changed_execution.reasons["connector-run:extract-inputs"] == (
        "configuration-changed"
    )


def test_declared_helper_change_invalidates_connector_cache(tmp_path) -> None:
    helper = tmp_path / "business_rule.txt"
    helper.write_text("first")
    calls = []

    def connector(_input):
        return ()

    def execute():
        calls.append(True)
        return ConnectorRun(
            id="extract", dataset_id="inputs", handler="extract",
            sequence=JsonRecordSequence.create("extract", (
                JsonRecord(id="record", class_id="item", payload={"value":helper.read_text()}),
            )),
        )

    def run():
        return run_connector_incremental(
            project_root=tmp_path, connector_id="extract", dataset=Dataset("inputs", ()),
            handler="extract", connector=connector, configuration={}, run=execute,
            implementation_dependencies=(helper,),
        )

    first, _ = run()
    _, cached = run()
    assert cached.reused == ("connector-run:extract",)
    helper.write_text("changed")
    changed, execution = run()
    assert first.sequence.records[0].payload == {"value":"first"}
    assert changed.sequence.records[0].payload == {"value":"changed"}
    assert execution.executed == ("connector-run:extract",)
    assert len(calls) == 2
