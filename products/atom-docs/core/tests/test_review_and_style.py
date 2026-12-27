"""Tests for fingerprint-bound independent Agent Review protocol, CLI, and MCP."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from atomdocs import (
    PresentationError,
    prepare_review_packet,
    record_review_verdict,
    verify_review_verdict,
)
from atomdocs_cli.cli import main
from atomdocs_cli.mcp_server import AtomDocsMcpServer


def _scaffold_project(root: Path) -> Path:
    assert main(["init", str(root), "--template", "minimal", "--name", "ReviewDemo", "--json"]) == 0
    return root


def _sample_verdict(
    fingerprint: str,
    *,
    draft_id: str = "document",
    verdict: str = "approved",
    blocking_open: bool = False,
) -> dict:
    findings = []
    if blocking_open:
        findings.append(
            {
                "id": "REV-001",
                "dimension": "numerical",
                "severity": "blocking",
                "location": "第9章",
                "quote": "总投资异常",
                "issue": "估算值与明细不符",
                "recommendation": "核对投资明细表",
                "status": "open",
            }
        )
    return {
        "schema_version": "1",
        "draft_id": draft_id,
        "content_fingerprint": fingerprint,
        "reviewer": {
            "agent": "independent-reviewer",
            "role": "独立审校总工",
            "model": "test-reviewer",
            "isolated_context": True,
        },
        "verdict": verdict,
        "dimensions": {
            "grounding": {"score": 5, "verdict": "pass", "notes": "事实完整溯源"},
            "style": {"score": 5, "verdict": "pass", "notes": "公文风格合规"},
        },
        "findings": findings,
        "summary": "审校完成。",
    }


def test_review_verdict_binds_fingerprint_and_detects_staleness(tmp_path: Path) -> None:
    project = _scaffold_project(tmp_path / "proj")
    packet = prepare_review_packet(project)
    fp = packet["content_fingerprint"]
    assert packet["current_review_status"]["status"] == "missing"

    # Blocking open finding cannot be approved
    with pytest.raises(ValueError, match="blocking findings remain open"):
        record_review_verdict(project, _sample_verdict(fp, verdict="approved", blocking_open=True))

    # Wrong fingerprint is rejected
    with pytest.raises(PresentationError, match="QG-REVIEW-STALE"):
        record_review_verdict(project, _sample_verdict("sha256:" + "0" * 64))

    # Valid approval persists and passes verification
    verdict, target_path, _ = record_review_verdict(project, _sample_verdict(fp))
    assert target_path.is_file()
    assert verdict.verdict == "approved"

    verified = verify_review_verdict(project, fp, draft_id="document")
    assert verified.passed is True
    assert verified.status == "approved"

    # Editing draft content invalidates the old signoff (stale)
    draft_file = project / packet["draft_source"]
    draft_file.write_text(draft_file.read_text(encoding="utf-8") + "\n补充修订段落。\n", encoding="utf-8")
    packet_after = prepare_review_packet(project)
    assert packet_after["content_fingerprint"] != fp
    assert packet_after["current_review_status"]["status"] == "stale"
    assert packet_after["current_review_status"]["passed"] is False


def test_review_cli_and_mcp_tools(tmp_path: Path, capsys) -> None:
    project = _scaffold_project(tmp_path / "proj_cli")
    capsys.readouterr()

    assert main(["review", "prepare", str(project), "--json"]) == 0
    prep = json.loads(capsys.readouterr().out)
    fp = prep["content_fingerprint"]

    # Status fails before signoff
    assert main(["review", "status", str(project), "--json"]) == 1
    status_before = json.loads(capsys.readouterr().out)
    assert status_before["status"] == "missing"

    # Record via MCP tool
    server = AtomDocsMcpServer(tmp_path)
    tools = {
        t["name"]
        for t in server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    }
    assert {"atomdocs_prepare_review", "atomdocs_record_review", "atomdocs_review_status"} <= tools

    rec_resp = server.handle_message(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "atomdocs_record_review",
                "arguments": {
                    "path": "proj_cli",
                    "verdict": _sample_verdict(fp, verdict="approved_with_notes"),
                },
            },
        }
    )
    rec_payload = json.loads(rec_resp["result"]["content"][0]["text"])
    assert rec_payload["status"] == "succeeded"

    # CLI status now succeeds
    assert main(["review", "status", str(project), "--json"]) == 0
    status_after = json.loads(capsys.readouterr().out)
    assert status_after["passed"] is True
    assert status_after["status"] == "approved_with_notes"
