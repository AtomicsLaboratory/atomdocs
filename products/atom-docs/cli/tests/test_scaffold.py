from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from atomdocs_cli.cli import main
from atomdocs_cli.mcp_server import AtomDocsMcpServer


def _call_tool(server: AtomDocsMcpServer, name: str, arguments: dict) -> dict:
    resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
    )
    assert resp is not None and "result" in resp
    result = resp["result"]
    assert result.get("isError") is False, f"Unexpected tool error: {result}"
    return result["structuredContent"]


@pytest.mark.parametrize("template", ["minimal"])
@pytest.mark.parametrize("name", ['云平台: 一期建设 #1 "试点"', "true", "2026-12-14"])
def test_init_preserves_project_name_as_text(tmp_path: Path, template: str, name: str) -> None:
    project = tmp_path / "demo"
    assert main(["init", str(project), "--template", template, "--name", name]) == 0
    content = yaml.safe_load((project / "atomdocs.yaml").read_text())["content"]
    title = content["drafts"][content["entry_draft"]]["title"]
    assert title == name
    assert yaml.safe_load((project / "data/project.yaml").read_text())["name"] == name


def test_cli_init_minimal_validates_and_builds(tmp_path: Path, capsys) -> None:
    proj = tmp_path / "min-demo"
    rc = main(["init", str(proj), "--template", "minimal", "--name", "最小测算工程", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "initialized"
    assert out["template"] == "minimal"

    rc_val = main(["validate", str(proj), "--json"])
    assert rc_val == 0
    rc_build = main(["build", str(proj), "--json"])
    assert rc_build == 0
    assert (proj / "dist/report.md").is_file()
    assert (proj / "dist/report.docx").is_file()
    assert (proj / "dist/report.pdf").is_file()
    assert (proj / "dist/report.docx").stat().st_size < 2 * 1024 * 1024
    assert "最小测算工程" in (proj / "dist/report.md").read_text(encoding="utf-8")


def test_mcp_init_minimal(tmp_path: Path) -> None:
    result = _call_tool(AtomDocsMcpServer(tmp_path), "atomdocs_init_project",
                        {"path": "report", "validate_after": False})
    assert result["template"] == "minimal"
    assert (tmp_path / "report" / "atomdocs.yaml").is_file()
