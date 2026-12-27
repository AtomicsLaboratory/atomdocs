"""Tests for atomdocs pack CLI subcommand and atomdocs_pack_bundle MCP tool."""

from __future__ import annotations

import json
from pathlib import Path
import zipfile

from atomdocs_cli.cli import main
from atomdocs_cli.mcp_server import AtomDocsMcpServer


def _scaffold_for_pack(root: Path) -> Path:
    assert main(["init", str(root), "--template", "minimal", "--name", "PackTest", "--json"]) == 0
    return root


def test_cli_pack_subcommand_produces_valid_zip(tmp_path: Path, capsys) -> None:
    project = _scaffold_for_pack(tmp_path / "demo")
    capsys.readouterr()
    rc = main(["pack", str(project), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "succeeded"
    assert payload["command"] == "pack"
    bundle_path = Path(payload["output_path"])
    assert bundle_path.is_file()
    with zipfile.ZipFile(bundle_path) as zf:
        assert "manifest.json" in zf.namelist()
        assert "04-审校与溯源/validation-report.json" in zf.namelist()


def test_mcp_pack_bundle_tool_succeeds(tmp_path: Path) -> None:
    project = _scaffold_for_pack(tmp_path / "demo_mcp")
    server = AtomDocsMcpServer(tmp_path)
    tools_resp = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert tools_resp is not None
    tool_names = {item["name"] for item in tools_resp["result"]["tools"]}
    assert "atomdocs_pack_bundle" in tool_names

    call_resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "atomdocs_pack_bundle",
                "arguments": {"path": "demo_mcp", "format": "zip"},
            },
        }
    )
    assert call_resp is not None
    result = json.loads(call_resp["result"]["content"][0]["text"])
    assert result["status"] == "succeeded"
    assert Path(result["output_path"]).is_file()
