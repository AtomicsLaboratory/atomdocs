"""Tests for Feishu Interactive Card 2.0 notifications and Git-native Review UI."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import threading
from urllib.request import Request, urlopen

from atomdocs_cli.cli import main
from atomdocs_cli.mcp_server import AtomDocsMcpServer
from atomdocs_cli.notify import compute_feishu_sign
from atomdocs_cli.review_store import sanitize_repo_url
from atomdocs_cli.review_ui import create_review_server


def _start_mock_feishu_server(response_body: dict[str, object] | None = None):
    received: list[dict[str, object]] = []
    reply = response_body if response_body is not None else {"code": 0, "msg": "success"}

    class _MockFeishu(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            received.append(body)
            raw = json.dumps(reply).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = HTTPServer(("127.0.0.1", 0), _MockFeishu)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}/hook", received


def _http_json(url: str, method: str = "GET", payload: dict[str, object] | None = None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = Request(url, data=data, headers=headers, method=method)
    with urlopen(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def _make_sample_project(tmp_path: Path) -> Path:
    proj = tmp_path / "demo-proj"
    rc = main(["init", str(proj), "--template", "minimal", "--name", "测试可研项目"])
    assert rc == 0
    decisions_path = proj / "data" / "decisions.json"
    decisions_path.parent.mkdir(parents=True, exist_ok=True)
    decisions_path.write_text(
        json.dumps(
            {
                "decisions": [
                    {
                        "code": "CONF-001",
                        "title": "软件开发费精确值与取整值差异 0.01 万元",
                        "severity": "warning",
                        "status": "pending",
                        "source_a": "工作量表精确乘积 234.89 万元",
                        "source_b": "说明取整口径 234.9 万元",
                        "impact": "展示精度差异",
                        "recommendation": "双列披露",
                        "resolution_note": "",
                        "decided_by": "",
                    }
                ]
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return proj


def test_sanitize_repo_url_strips_credentials():
    assert (
        sanitize_repo_url("http://" + "user:dummy" + "@example.org/org/demo.git")
        == "http://example.org/org/demo"
    )
    assert sanitize_repo_url("git@github.com:org/repo.git") == "https://github.com/org/repo"


def test_feishu_notify_dry_run_and_live_webhook_with_signature(tmp_path: Path, capsys):
    proj = _make_sample_project(tmp_path)
    capsys.readouterr()
    out_json = tmp_path / "feishu-card.json"

    # 1) Dry-run CLI
    rc = main(
        [
            "notify",
            str(proj),
            "--dry-run",
            "--review-url",
            "http://127.0.0.1:4321",
            "--secret",
            "my-secret",
            "--output",
            str(out_json),
            "--json",
        ]
    )
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "succeeded"
    assert data["channel"] == "feishu"
    assert data["delivery"]["dry_run"] is True
    payload = data["payload"]
    assert payload["msg_type"] == "interactive"
    assert payload["card"]["schema"] == "2.0"
    assert payload["sign"] == compute_feishu_sign("my-secret", payload["timestamp"])
    assert out_json.is_file()

    # 2) Live HTTP POST to mock Feishu webhook
    mock_srv, webhook_url, received = _start_mock_feishu_server()
    try:
        rc2 = main(
            [
                "notify",
                str(proj),
                "--webhook",
                webhook_url,
                "--secret",
                "my-secret",
                "--review-url",
                "http://127.0.0.1:4321",
                "--note",
                "请总工核对 CONF-001",
                "--json",
            ]
        )
        assert rc2 == 0
        out2 = json.loads(capsys.readouterr().out)
        assert out2["delivery"]["delivered"] is True
        assert len(received) == 1
        assert received[0]["card"]["schema"] == "2.0"
        assert "CONF-001" in json.dumps(received[0], ensure_ascii=False)
    finally:
        mock_srv.shutdown()
        mock_srv.server_close()


def test_review_ui_server_full_annotation_conflict_verdict_and_feishu_loop(tmp_path: Path, capsys):
    proj = _make_sample_project(tmp_path)
    capsys.readouterr()
    mock_feishu, webhook_url, feishu_received = _start_mock_feishu_server()
    review_srv, _cfg, base_url = create_review_server(
        proj,
        host="127.0.0.1",
        port=0,
        webhook_url=webhook_url,
    )
    thread = threading.Thread(target=review_srv.serve_forever, daemon=True)
    thread.start()
    try:
        # 1) HTML page renders
        with urlopen(f"{base_url}/", timeout=10) as resp:
            html = resp.read().decode("utf-8")
            assert resp.status == 200
            assert "AtomDocs Review" in html

        # 2) State API returns blocks, decisions, Feishu preview
        status, state = _http_json(f"{base_url}/api/state")
        assert status == 200
        assert state["feishu"]["webhook_configured"] is True
        assert len(state["decisions"]) == 1
        assert state["decisions"][0]["code"] == "CONF-001"
        first_block_id = state["blocks"][0]["id"]

        # 3) Add inline human comment
        status, created = _http_json(
            f"{base_url}/api/comments",
            method="POST",
            payload={
                "block_id": first_block_id,
                "location": f"第1章 · #{first_block_id}",
                "quote": "测试引用片段",
                "comment": "请核实预算口径",
                "recommendation": "补充双列说明",
                "dimension": "numerical",
                "severity": "major",
                "author": "张总工",
            },
        )
        assert status == 201
        cid = created["comment"]["id"]
        assert cid == "CMT-001"
        assert (proj / "data" / "review-comments.json").is_file()

        # 4) Resolve conflict CONF-001
        status, dec_res = _http_json(
            f"{base_url}/api/decisions/CONF-001/resolve",
            method="POST",
            payload={
                "status": "resolved",
                "resolution_note": "统一采用 234.89 万元精确值并附注说明",
                "decided_by": "张总工",
            },
        )
        assert status == 200
        assert dec_res["decision"]["status"] == "resolved"

        # 5) Submit verdict + trigger Feishu status card
        status, verdict_res = _http_json(
            f"{base_url}/api/verdict",
            method="POST",
            payload={
                "reviewer_name": "张总工",
                "reviewer_role": "可研审校总工",
                "verdict": "changes_requested",
                "summary": "请按 CMT-001 修订投资说明",
                "merge_comments": True,
                "notify_feishu": True,
            },
        )
        assert status == 200
        assert verdict_res["verdict"]["verdict"] == "changes_requested"
        assert verdict_res["notification"]["delivery"]["delivered"] is True
        assert len(feishu_received) == 1
        assert feishu_received[0]["card"]["header"]["template"] == "red"

        # 6) Verify MCP tools read back comments & notify cleanly
        mcp = AtomDocsMcpServer(proj)
        cmt_resp = mcp.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "atomdocs_review_comments", "arguments": {"status": "open"}},
            }
        )
        assert cmt_resp is not None
        cmt_payload = json.loads(cmt_resp["result"]["content"][0]["text"])
        assert cmt_payload["count"] == 1
        assert cmt_payload["comments"][0]["id"] == "CMT-001"
        assert cmt_payload["pending_decisions"] == []

        notify_resp = mcp.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "atomdocs_notify",
                    "arguments": {"channel": "feishu", "dry_run": True, "review_url": base_url},
                },
            }
        )
        assert notify_resp is not None
        notify_payload = json.loads(notify_resp["result"]["content"][0]["text"])
        assert notify_payload["payload"]["card"]["schema"] == "2.0"

        # 7) Export static review.html
        rc_exp = main(["review", "export", str(proj), "--json"])
        assert rc_exp == 0
        exp_out = json.loads(capsys.readouterr().out)
        assert Path(exp_out["path"]).is_file()
    finally:
        review_srv.shutdown()
        review_srv.server_close()
        mock_feishu.shutdown()
        mock_feishu.server_close()
