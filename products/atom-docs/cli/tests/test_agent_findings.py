"""A failing build must surface the same repair evidence via all adapters."""
import json
from pathlib import Path
import shutil

import pytest
import yaml

from atomdocs import RecordError, collect_findings, diagnostic_fingerprint, validate
from atomdocs_cli.cli import main
from atomdocs_cli.mcp_server import AtomDocsMcpServer


def test_agent_finds_field_errors_without_copying_the_payload(tmp_path, capsys):
    root = tmp_path / "p"
    shutil.copytree(Path(__file__).resolve().parents[4] / "fixtures/compiler-project", root)
    source = root / "data/project.yaml"
    record = yaml.safe_load(source.read_text())
    record["budget"] = "not-a-number"
    record.pop("owner")
    source.write_text(yaml.safe_dump(record, allow_unicode=True))
    with pytest.raises(RecordError) as failed:
        validate(root)
    sdk = collect_findings(failed.value)
    assert sdk[0]["fingerprint"] == diagnostic_fingerprint(sdk[0])
    assert {tuple(e["loc"]) for e in sdk[0]["validation_errors"]} >= {("owner",), ("budget",)}
    assert "not-a-number" not in json.dumps(sdk)
    assert sdk[0]["evidence_refs"]
    assert main(["validate", "--json", str(root)]) == 1
    cli = json.loads(capsys.readouterr().out)
    assert cli["diagnostic"]["category"] == "RecordError"
    assert cli["findings"] == json.loads(json.dumps(sdk))
    mcp = AtomDocsMcpServer(root)._tool_diagnostics({})
    assert mcp["findings"] == sdk


def test_gate_only_failure_has_a_fallback():
    error = RecordError("[QG-DEMO] missing")
    assert collect_findings(error) == [error.diagnostic.as_dict()]
