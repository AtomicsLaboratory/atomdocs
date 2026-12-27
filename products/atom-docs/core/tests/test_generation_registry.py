import pytest

from atomdocs import (
    ContentError,
    ContentSpec,
    DraftSpec,
    load_generation_registry,
    load_template,
    save_generation_registry,
)

ACCEPTED_RESULT = {
    "generator_id": "summary",
    "generator_version": "1.0.0",
    "provider_id": "provider",
    "model": "model-1",
    "request_fingerprint": "req",
    "instruction_fingerprint": "instr",
    "parameter_fingerprint": "param",
    "scope_fingerprint": "scope",
    "value": "摘要正文",
    "output_fingerprint": "out",
    "fingerprint": "accepted",
    "evidence": [],
}

REGISTRY = {
    "schema_version": "1",
    "segments": {
        "seg-01": {
            "generator": "summary",
            "instruction": "写摘要",
            "scope": {
                "slots": [],
                "blocks": [],
                "resources": [],
                "diagnostics": [],
            },
            "output_kind": "prose",
            "state": "accepted",
            "block_ids": ["seg-01"],
            "accepted_result": ACCEPTED_RESULT,
        }
    },
}

MARKDOWN = (
    "# 标题\n\n"
    "<!-- @gen:seg-01:start -->\n\n"
    "摘要正文\n\n"
    "<!-- @gen:seg-01:end -->\n"
)


def _write_project(tmp_path) -> None:
    (tmp_path / "content.md").write_text(MARKDOWN, encoding="utf-8")
    (tmp_path / "content.generated.yaml").write_text(
        "schema_version: '1'\nsegments:\n"
        "  seg-01:\n"
        "    generator: summary\n"
        "    instruction: 写摘要\n"
        "    scope: {slots: [], blocks: [], resources: [], diagnostics: []}\n"
        "    output_kind: prose\n"
        "    state: accepted\n"
        "    block_ids: [seg-01]\n"
        "    accepted_result:\n"
        "      generator_id: summary\n"
        "      generator_version: 1.0.0\n"
        "      provider_id: provider\n"
        "      model: model-1\n"
        "      request_fingerprint: req\n"
        "      instruction_fingerprint: instr\n"
        "      parameter_fingerprint: param\n"
        "      scope_fingerprint: scope\n"
        "      value: 摘要正文\n"
        "      output_fingerprint: out\n"
        "      fingerprint: accepted\n"
        "      evidence: []\n",
        encoding="utf-8",
    )


def test_registry_load_save_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "content.generated.yaml"
    save_generation_registry(path, REGISTRY)

    loaded = load_generation_registry(path)

    assert loaded == REGISTRY
    assert loaded["segments"]["seg-01"]["state"] == "accepted"


def test_registry_load_missing_file_yields_empty_registry(tmp_path: Path) -> None:
    loaded = load_generation_registry(tmp_path / "missing.generated.yaml")

    assert loaded == {"schema_version": "1", "segments": {}}


def test_registry_rejects_unsupported_state(tmp_path: Path) -> None:
    path = tmp_path / "content.generated.yaml"
    path.write_text(
        "schema_version: '1'\nsegments:\n"
        "  seg-01:\n"
        "    generator: g\n"
        "    instruction: x\n"
        "    state: shipped\n",
        encoding="utf-8",
    )

    with pytest.raises(ContentError, match="unsupported state"):
        load_generation_registry(path)


def test_load_template_restores_generated_segment_from_registry(tmp_path: Path) -> None:
    _write_project(tmp_path)
    spec = ContentSpec(drafts={"report": DraftSpec(title="报告", source="content.md")})

    template = load_template(
        spec,
        tmp_path,
        (tmp_path,),
        segment_registry=load_generation_registry(
            tmp_path / "content.generated.yaml"
        ),
    )

    generated = [
        definition
        for definition in template.graph.nodes
        if definition.generation is not None
    ]
    assert len(generated) == 1
    block = generated[0]
    assert block.id == "seg-01"
    assert block.generation.generator_id == "summary"
    assert block.generation.segment_id == "seg-01"
    assert block.generation.accepted_result is not None
    assert block.generation.accepted_result.value == "摘要正文"


def test_load_template_rejects_anchor_without_registry_entry(
    tmp_path: Path,
) -> None:
    (tmp_path / "content.md").write_text(MARKDOWN, encoding="utf-8")
    spec = ContentSpec(drafts={"report": DraftSpec(title="报告", source="content.md")})

    with pytest.raises(ContentError, match="is not registered"):
        load_template(spec, tmp_path, (tmp_path,), segment_registry={})


def test_load_template_rejects_anchor_without_registry(tmp_path: Path) -> None:
    (tmp_path / "content.md").write_text(MARKDOWN, encoding="utf-8")
    spec = ContentSpec(drafts={"report": DraftSpec(title="报告", source="content.md")})

    with pytest.raises(ContentError, match="has no status registry"):
        load_template(spec, tmp_path, (tmp_path,))
