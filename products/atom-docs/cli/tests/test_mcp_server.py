from __future__ import annotations

import ast
import io
import json
import shutil
from pathlib import Path

from atomdocs_cli.cli import main
from atomdocs_cli.mcp_server import AtomDocsMcpServer, serve_stdio


ROOT = Path(__file__).resolve().parents[4]
EXAMPLE = ROOT / "fixtures" / "compiler-project"


def _copy_example(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns("output"))
    return project


def test_mcp_server_imports_only_public_core_package() -> None:
    source_path = (
        ROOT
        / "products"
        / "atom-docs"
        / "cli"
        / "src"
        / "atomdocs_cli"
        / "mcp_server.py"
    )
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    core_imports = {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        and node.module is not None
        and node.module.startswith("atomdocs")
        and not node.module.startswith("atomdocs_cli")
    }
    assert core_imports == {"atomdocs"}


def test_mcp_lifecycle_tools_and_resources(tmp_path: Path) -> None:
    project = _copy_example(tmp_path)
    server = AtomDocsMcpServer(project)

    init_resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-03-26"},
        }
    )
    assert init_resp is not None
    assert init_resp["result"]["serverInfo"]["name"] == "atomdocs-mcp"
    assert init_resp["result"]["protocolVersion"] == "2025-03-26"

    # Notifications without id must produce no response.
    assert (
        server.handle_message(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
        is None
    )

    tools_resp = server.handle_message(
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    )
    assert tools_resp is not None
    tool_names = {tool["name"] for tool in tools_resp["result"]["tools"]}
    assert {
        "atomdocs_project_info",
        "atomdocs_list_classes",
        "atomdocs_list_objects",
        "atomdocs_get_object",
        "atomdocs_list_sources",
        "atomdocs_validate",
        "atomdocs_diagnostics",
        "atomdocs_build",
        "atomdocs_read_source",
        "atomdocs_patch_source",
    }.issubset(tool_names)

    resources_resp = server.handle_message(
        {"jsonrpc": "2.0", "id": 3, "method": "resources/list"}
    )
    assert resources_resp is not None
    uris = {res["uri"] for res in resources_resp["result"]["resources"]}
    assert uris == {
        "atomdocs://project/info",
        "atomdocs://project/classes",
        "atomdocs://project/diagnostics",
    }

    info_res = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "resources/read",
            "params": {"uri": "atomdocs://project/info"},
        }
    )
    assert info_res is not None
    info_payload = json.loads(info_res["result"]["contents"][0]["text"])
    assert info_payload["project"] == str(project.resolve())
    assert info_payload["object_count"] >= 1


def test_mcp_inspect_validate_and_build_tools(tmp_path: Path) -> None:
    project = _copy_example(tmp_path)
    server = AtomDocsMcpServer(project)

    classes_resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "atomdocs_list_classes", "arguments": {}},
        }
    )
    assert classes_resp is not None
    assert classes_resp["result"]["isError"] is False
    classes = classes_resp["result"]["structuredContent"]["classes"]
    assert len(classes) >= 1

    objects_resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {
                "name": "atomdocs_list_objects",
                "arguments": {"include_properties": True},
            },
        }
    )
    assert objects_resp is not None
    objects = objects_resp["result"]["structuredContent"]["objects"]
    assert len(objects) >= 1
    first_id = objects[0]["id"]

    get_resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {
                "name": "atomdocs_get_object",
                "arguments": {"object_id": first_id},
            },
        }
    )
    assert get_resp is not None
    assert get_resp["result"]["structuredContent"]["object"]["id"] == first_id

    val_resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 13,
            "method": "tools/call",
            "params": {"name": "atomdocs_validate", "arguments": {}},
        }
    )
    assert val_resp is not None
    assert val_resp["result"]["structuredContent"]["status"] == "succeeded"
    assert not (project / "output" / "report.md").exists()

    build_resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 14,
            "method": "tools/call",
            "params": {"name": "atomdocs_build", "arguments": {}},
        }
    )
    assert build_resp is not None
    assert build_resp["result"]["structuredContent"]["status"] == "succeeded"
    assert (project / "output" / "report.md").is_file()


def test_mcp_source_guard_and_rollback(tmp_path: Path) -> None:
    project = _copy_example(tmp_path)
    server = AtomDocsMcpServer(project)

    # Path escape must be rejected.
    escape_resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 20,
            "method": "tools/call",
            "params": {
                "name": "atomdocs_read_source",
                "arguments": {"file": "../outside.txt"},
            },
        }
    )
    assert escape_resp is not None
    assert escape_resp["result"]["isError"] is True

    read_resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 21,
            "method": "tools/call",
            "params": {
                "name": "atomdocs_read_source",
                "arguments": {"file": "atomdocs.yaml"},
            },
        }
    )
    assert read_resp is not None
    original = read_resp["result"]["structuredContent"]
    assert original["fingerprint"]

    # Corrupting atomdocs.yaml with rollback_on_failure=True must restore the file.
    bad_patch = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 22,
            "method": "tools/call",
            "params": {
                "name": "atomdocs_patch_source",
                "arguments": {
                    "file": "atomdocs.yaml",
                    "expected_fingerprint": original["fingerprint"],
                    "content": "invalid: [yaml: :::",
                    "validate_after": True,
                    "rollback_on_failure": True,
                },
            },
        }
    )
    assert bad_patch is not None
    payload = bad_patch["result"]["structuredContent"]
    assert payload["validation"]["status"] == "failed"
    assert payload["rolled_back"] is True
    assert (project / "atomdocs.yaml").read_text(encoding="utf-8") == original["content"]


def test_mcp_stdio_framing_and_init_config(tmp_path: Path, capsys) -> None:
    project = _copy_example(tmp_path)

    exit_code = main(["mcp", "-p", str(project), "--init-config"])
    assert exit_code == 0
    config_file = project / ".vscode" / "mcp.json"
    assert config_file.is_file()
    config_data = json.loads(config_file.read_text(encoding="utf-8"))
    assert config_data["servers"]["atomdocs"]["command"] == "atomdocs"
    assert config_data["servers"]["atomdocs"]["args"] == [
        "mcp",
        "-p",
        str(project.resolve()),
    ]
    capsys.readouterr()

    # Running again without --force fails safely.
    assert main(["mcp", "-p", str(project), "--init-config"]) == 1
    capsys.readouterr()

    # End-to-end stdio stream test.
    requests = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "ping"},
        {"jsonrpc": "2.0", "id": 3, "method": "shutdown"},
    ]
    source = io.BytesIO(
        ("\n".join(json.dumps(req) for req in requests) + "\n").encode("utf-8")
    )
    sink = io.BytesIO()
    assert serve_stdio(project, source, sink) == 0
    responses = [
        json.loads(line)
        for line in sink.getvalue().decode("utf-8").splitlines()
        if line.strip()
    ]
    assert [resp["id"] for resp in responses] == [1, 2, 3]
    assert responses[0]["result"]["serverInfo"]["name"] == "atomdocs-mcp"
