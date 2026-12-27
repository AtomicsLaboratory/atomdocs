"""Lightweight Git-native Review & Annotation UI + HTTP server for AtomDocs."""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import mimetypes
from pathlib import Path
import threading
from typing import Any
from urllib.parse import unquote, urlparse

from atomdocs import prepare_review_packet, record_review_verdict
from atomdocs.build_pipeline import _compile_draft_only
from atomdocs.project import load_project
from atomdocs.review import review_verdict_path

from .notify import (
    FeishuAdapter,
    NotifyEvent,
    build_review_summary,
    resolve_feishu_secret,
    resolve_feishu_webhook,
    send_notification,
)
from .review_store import (
    DECISIONS_REL_PATH,
    REVIEW_COMMENTS_REL_PATH,
    add_review_comment,
    delete_review_comment,
    git_auto_commit,
    load_decisions,
    load_review_comments,
    resolve_decision,
    update_review_comment,
)


def _serialize_content_blocks(project_root: Path, draft_id: str | None = None) -> dict[str, Any]:
    project = load_project(project_root)
    target_draft = draft_id or project.manifest.content.resolved_entry_draft()
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        content = _compile_draft_only(project, target_draft)

    resources_by_id = {
        res.id: res for res in getattr(content, "resources", ())
    }

    blocks_out: list[dict[str, Any]] = []
    current_chapter = "文档概览"
    for blk in content.blocks:
        if blk.kind == "document":
            continue
        if blk.kind == "heading" and blk.depth == 1:
            current_chapter = blk.text.strip() or current_chapter
        item: dict[str, Any] = {
            "id": blk.id,
            "kind": blk.kind,
            "depth": blk.depth,
            "role": blk.role or "",
            "chapter": current_chapter,
            "text": blk.text,
            "language": blk.language,
            "items": list(blk.items),
            "rows": [list(r) for r in blk.rows],
            "alt_text": blk.alt_text,
        }
        if blk.kind == "media" and blk.resource_id:
            res = resources_by_id.get(blk.resource_id)
            if res is not None:
                try:
                    rel = res.path.resolve().relative_to(project.root.resolve()).as_posix()
                except ValueError:
                    rel = res.source
                item["media_rel"] = rel
                item["media_type"] = res.media_type
        if blk.references:
            item["references"] = [
                {
                    "kind": getattr(ref, "kind", ""),
                    "target": getattr(ref, "target", ""),
                    "label": getattr(ref, "label", ""),
                }
                for ref in blk.references
            ]
        blocks_out.append(item)

    outline = [
        {"id": entry.block_id, "depth": entry.depth, "title": entry.title}
        for entry in content.outline()
    ]
    return {
        "draft_id": target_draft,
        "content_fingerprint": content.fingerprint,
        "blocks": blocks_out,
        "outline": outline,
    }


def _load_existing_verdict(project_root: Path) -> dict[str, Any] | None:
    path = review_verdict_path(project_root)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except Exception:
        return None


def assemble_review_state(
    project_root: str | Path,
    *,
    draft_id: str | None = None,
    review_url: str | None = None,
    webhook_url: str | None = None,
    secret: str | None = None,
    static_mode: bool = False,
) -> dict[str, Any]:
    root = Path(project_root).resolve()
    summary = build_review_summary(root, draft_id=draft_id)
    compiled = _serialize_content_blocks(root, draft_id=summary.draft_id)
    decisions = load_decisions(root)
    comments = [c.model_dump(mode="json") for c in load_review_comments(root)]
    verdict_doc = _load_existing_verdict(root)

    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        packet = prepare_review_packet(root, draft_id=summary.draft_id)

    feishu_adapter = FeishuAdapter()
    feishu_preview = feishu_adapter.build_payload(
        summary,
        review_url=review_url or "http://127.0.0.1:4321",
        event="build",
    )

    resolved_webhook = resolve_feishu_webhook(webhook_url)
    resolved_secret = resolve_feishu_secret(secret)

    return {
        "static_mode": static_mode,
        "summary": summary.as_dict(),
        "draft_id": compiled["draft_id"],
        "content_fingerprint": compiled["content_fingerprint"],
        "blocks": compiled["blocks"],
        "outline": compiled["outline"],
        "input_files": packet.get("input_files") or [],
        "decisions": decisions,
        "comments": comments,
        "verdict_doc": verdict_doc,
        "feishu": {
            "webhook_configured": bool(resolved_webhook),
            "secret_configured": bool(resolved_secret),
            "preview_payload": feishu_preview,
        },
        "review_url": review_url or "",
    }


def render_review_html(*, static_state: dict[str, Any] | None = None) -> str:
    """Render the self-contained Review & Annotation SPA."""
    embedded = (
        json.dumps(static_state, ensure_ascii=False).replace("</", "<\\/")
        if static_state is not None
        else "null"
    )
    return _REVIEW_HTML_TEMPLATE.replace("__ATOMDOCS_STATIC_STATE__", embedded)


def export_static_review_html(
    project_root: str | Path,
    *,
    output: Path | None = None,
    draft_id: str | None = None,
    review_url: str | None = None,
) -> Path:
    root = Path(project_root).resolve()
    state = assemble_review_state(
        root,
        draft_id=draft_id,
        review_url=review_url,
        static_mode=True,
    )
    html = render_review_html(static_state=state)
    target = (output if output is not None else root / "dist" / "review.html").resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(html, encoding="utf-8")
    return target


def _safe_child_path(base_dir: Path, raw_rel: str) -> Path | None:
    rel = unquote(raw_rel).lstrip("/")
    if not rel or ".." in Path(rel).parts:
        return None
    candidate = (base_dir / rel).resolve()
    try:
        candidate.relative_to(base_dir.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


class ReviewServerConfig:
    def __init__(
        self,
        project_root: Path,
        *,
        draft_id: str | None = None,
        public_url: str = "",
        webhook_url: str = "",
        secret: str = "",
        auto_commit: bool = False,
    ) -> None:
        self.project_root = project_root.resolve()
        self.draft_id = draft_id
        self.public_url = public_url.rstrip("/")
        self.webhook_url = webhook_url
        self.secret = secret
        self.auto_commit = auto_commit
        self.lock = threading.Lock()


def create_review_server(
    project_root: str | Path,
    *,
    host: str = "127.0.0.1",
    port: int = 4321,
    draft_id: str | None = None,
    public_url: str | None = None,
    webhook_url: str | None = None,
    secret: str | None = None,
    auto_commit: bool = False,
) -> tuple[ThreadingHTTPServer, ReviewServerConfig, str]:
    root = Path(project_root).resolve()
    resolved_webhook = resolve_feishu_webhook(webhook_url)
    resolved_secret = resolve_feishu_secret(secret)

    cfg = ReviewServerConfig(
        root,
        draft_id=draft_id,
        public_url=(public_url or "").strip(),
        webhook_url=resolved_webhook,
        secret=resolved_secret,
        auto_commit=auto_commit,
    )

    class _Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_bytes(
            self,
            body: bytes,
            *,
            content_type: str,
            status: int = HTTPStatus.OK,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(raw, content_type="application/json; charset=utf-8", status=status)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length > 0 else b"{}"
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("Request body must be a JSON object")
            return parsed

        def _effective_review_url(self) -> str:
            if cfg.public_url:
                return cfg.public_url
            host_header = self.headers.get("Host")
            if host_header:
                return f"http://{host_header}"
            return f"http://{host}:{self.server.server_port}"

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path in ("/", "/index.html"):
                html = render_review_html(static_state=None).encode("utf-8")
                self._send_bytes(html, content_type="text/html; charset=utf-8")
                return

            if path == "/api/health":
                self._send_json({"ok": True, "project": str(cfg.project_root)})
                return

            if path == "/api/state":
                try:
                    with cfg.lock:
                        state = assemble_review_state(
                            cfg.project_root,
                            draft_id=cfg.draft_id,
                            review_url=self._effective_review_url(),
                            webhook_url=cfg.webhook_url,
                            secret=cfg.secret,
                            static_mode=False,
                        )
                    self._send_json(state)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.INTERNAL_SERVER_ERROR)
                return

            if path.startswith("/artifacts/"):
                target = _safe_child_path(cfg.project_root / "dist", path.removeprefix("/artifacts/"))
                if target is None:
                    self._send_json({"error": "Artifact not found"}, status=HTTPStatus.NOT_FOUND)
                    return
                ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                self._send_bytes(
                    target.read_bytes(),
                    content_type=ctype,
                    extra_headers={"Content-Disposition": f'inline; filename="{target.name}"'},
                )
                return

            if path.startswith("/inputs/"):
                target = _safe_child_path(cfg.project_root / "inputs", path.removeprefix("/inputs/"))
                if target is None:
                    self._send_json({"error": "Input file not found"}, status=HTTPStatus.NOT_FOUND)
                    return
                ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                self._send_bytes(target.read_bytes(), content_type=ctype)
                return

            if path.startswith("/project-files/"):
                target = _safe_child_path(cfg.project_root, path.removeprefix("/project-files/"))
                if target is None:
                    self._send_json({"error": "File not found"}, status=HTTPStatus.NOT_FOUND)
                    return
                ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                self._send_bytes(target.read_bytes(), content_type=ctype)
                return

            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            try:
                body = self._read_json()
            except Exception as exc:
                self._send_json({"error": f"Invalid JSON: {exc}"}, status=HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/comments":
                try:
                    with cfg.lock:
                        compiled = _serialize_content_blocks(cfg.project_root, draft_id=cfg.draft_id)
                        body.setdefault("content_fingerprint", compiled["content_fingerprint"])
                        comment, target = add_review_comment(cfg.project_root, body)
                    self._send_json(
                        {
                            "status": "created",
                            "comment": comment.model_dump(mode="json"),
                            "path": str(target),
                        },
                        status=HTTPStatus.CREATED,
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                return

            if path.startswith("/api/decisions/") and path.endswith("/resolve"):
                code = unquote(
                    path.removeprefix("/api/decisions/").removesuffix("/resolve")
                )
                try:
                    with cfg.lock:
                        updated, target = resolve_decision(
                            cfg.project_root,
                            code,
                            status=str(body.get("status") or "resolved"),  # type: ignore[arg-type]
                            resolution_note=str(body.get("resolution_note") or ""),
                            decided_by=str(body.get("decided_by") or ""),
                        )
                    self._send_json(
                        {"status": "updated", "decision": updated, "path": str(target)}
                    )
                except KeyError as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.NOT_FOUND)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/verdict":
                try:
                    with cfg.lock:
                        compiled = _serialize_content_blocks(cfg.project_root, draft_id=cfg.draft_id)
                        existing = _load_existing_verdict(cfg.project_root) or {}
                        human_comments = load_review_comments(cfg.project_root)

                        # Merge existing non-CMT findings with current human comments
                        merged_findings: list[dict[str, Any]] = []
                        if bool(body.get("merge_comments", True)):
                            for f in existing.get("findings") or []:
                                if isinstance(f, dict) and not str(f.get("id", "")).startswith("CMT-"):
                                    merged_findings.append(f)
                            for c in human_comments:
                                merged_findings.append(
                                    {
                                        "id": c.id,
                                        "dimension": c.dimension,
                                        "severity": c.severity,
                                        "location": c.location,
                                        "quote": c.quote,
                                        "issue": c.comment,
                                        "recommendation": c.recommendation or c.comment,
                                        "status": "resolved" if c.status == "resolved" else "open",
                                    }
                                )
                        else:
                            merged_findings = list(existing.get("findings") or [])

                        reviewer_name = str(body.get("reviewer_name") or "人工审校总工").strip()
                        reviewer_role = str(body.get("reviewer_role") or "人工审校专家").strip()
                        decision_val = str(body.get("verdict") or "changes_requested").strip()
                        summary_text = str(body.get("summary") or "").strip()
                        if not summary_text:
                            raise ValueError("请填写审校总评摘要（summary）")

                        verdict_payload = {
                            "schema_version": "1",
                            "draft_id": compiled["draft_id"],
                            "content_fingerprint": compiled["content_fingerprint"],
                            "reviewer": {
                                "agent": f"human:{reviewer_name}",
                                "role": reviewer_role,
                                "model": "human-review-ui",
                                "isolated_context": True,
                            },
                            "verdict": decision_val,
                            "dimensions": existing.get("dimensions") or {},
                            "findings": merged_findings,
                            "summary": summary_text,
                        }
                        verdict, target_path, fp = record_review_verdict(
                            cfg.project_root,
                            verdict_payload,
                        )

                        git_result: dict[str, Any] = {"committed": False}
                        should_commit = bool(body.get("auto_commit", cfg.auto_commit))
                        if should_commit:
                            git_result = git_auto_commit(
                                cfg.project_root,
                                [
                                    str(REVIEW_COMMENTS_REL_PATH),
                                    str(DECISIONS_REL_PATH),
                                    "data/review-verdict.json",
                                ],
                                f"review({compiled['draft_id']}): {decision_val} by {reviewer_name}",
                            )

                        notify_result: dict[str, Any] | None = None
                        push_feishu = bool(body.get("notify_feishu", False))
                        effective_webhook = str(body.get("webhook_url") or "").strip() or cfg.webhook_url
                        effective_secret = str(body.get("secret") or "").strip() or cfg.secret
                        if push_feishu and effective_webhook:
                            ev: NotifyEvent = (
                                "approved"
                                if decision_val in ("approved", "approved_with_notes")
                                else "changes_requested"
                            )
                            note_msg = f"审校人：**{reviewer_name}**（{reviewer_role}）\n审校结论：{summary_text}"
                            notify_result = send_notification(
                                cfg.project_root,
                                channel="feishu",
                                webhook_url=effective_webhook,
                                secret=effective_secret or None,
                                review_url=self._effective_review_url(),
                                draft_id=compiled["draft_id"],
                                event=ev,
                                note=note_msg,
                                dry_run=False,
                            )

                    self._send_json(
                        {
                            "status": "succeeded",
                            "path": str(target_path),
                            "fingerprint": fp,
                            "verdict": verdict.model_dump(mode="json"),
                            "git": git_result,
                            "notification": notify_result,
                        }
                    )
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/notify/feishu":
                try:
                    dry_run = bool(body.get("dry_run", False))
                    webhook = str(body.get("webhook_url") or "").strip() or cfg.webhook_url
                    secret_val = str(body.get("secret") or "").strip() or cfg.secret
                    event_val: NotifyEvent = str(body.get("event") or "build")  # type: ignore[assignment]
                    note_val = str(body.get("note") or "").strip() or None
                    review_link = str(body.get("review_url") or "").strip() or self._effective_review_url()
                    if webhook and bool(body.get("remember_webhook", False)):
                        cfg.webhook_url = webhook
                        if secret_val:
                            cfg.secret = secret_val
                    with cfg.lock:
                        res = send_notification(
                            cfg.project_root,
                            channel="feishu",
                            webhook_url=webhook or None,
                            secret=secret_val or None,
                            review_url=review_link,
                            draft_id=cfg.draft_id,
                            event=event_val,
                            note=note_val,
                            dry_run=dry_run,
                        )
                    self._send_json(res)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                return

            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

        def do_PATCH(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            if path.startswith("/api/comments/"):
                comment_id = unquote(path.removeprefix("/api/comments/"))
                try:
                    body = self._read_json()
                    with cfg.lock:
                        updated, target = update_review_comment(
                            cfg.project_root, comment_id, body
                        )
                    self._send_json(
                        {
                            "status": "updated",
                            "comment": updated.model_dump(mode="json"),
                            "path": str(target),
                        }
                    )
                except KeyError as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.NOT_FOUND)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                return
            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

        def do_DELETE(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            if path.startswith("/api/comments/"):
                comment_id = unquote(path.removeprefix("/api/comments/"))
                try:
                    with cfg.lock:
                        target = delete_review_comment(cfg.project_root, comment_id)
                    self._send_json({"status": "deleted", "id": comment_id, "path": str(target)})
                except KeyError as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.NOT_FOUND)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
                return
            self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)

    server = ThreadingHTTPServer((host, port), _Handler)
    actual_port = server.server_address[1]
    effective_url = cfg.public_url or f"http://{host}:{actual_port}"
    return server, cfg, effective_url


_REVIEW_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>AtomDocs Review · 在线审阅与批注</title>
<style>
  :root {
    --bg: #fafafa;
    --surface: #ffffff;
    --surface-subtle: #f4f4f5;
    --border: #e4e4e7;
    --border-strong: #d4d4d8;
    --text: #18181b;
    --text-secondary: #52525b;
    --text-muted: #71717a;
    --accent: #18181b;
    --accent-blue: #2563eb;
    --green: #059669;
    --green-bg: #ecfdf5;
    --amber: #d97706;
    --amber-bg: #fffbeb;
    --red: #dc2626;
    --red-bg: #fef2f2;
    --blue-bg: #eff6ff;
    --radius: 8px;
    --font-sans: -apple-system, BlinkMacSystemFont, "PingFang SC", "Noto Sans SC", "Inter", sans-serif;
    --font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  }
  * { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0; height: 100%;
    background: var(--bg); color: var(--text);
    font-family: var(--font-sans); font-size: 14px; line-height: 1.6;
    -webkit-font-smoothing: antialiased;
  }
  .app { display: flex; flex-direction: column; height: 100vh; overflow: hidden; }

  /* Topbar */
  .topbar {
    height: 54px; flex: 0 0 54px;
    background: var(--surface); border-bottom: 1px solid var(--border);
    display: flex; align-items: center; justify-content: space-between;
    padding: 0 18px; gap: 12px; z-index: 20;
  }
  .brand { display: flex; align-items: center; gap: 10px; min-width: 0; }
  .brand-mark {
    width: 24px; height: 24px; border-radius: 6px; background: var(--text);
    color: #fff; font-weight: 700; font-size: 12px;
    display: inline-flex; align-items: center; justify-content: center; flex-shrink: 0;
  }
  .brand-title { font-weight: 600; font-size: 14px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .brand-sub { color: var(--text-muted); font-size: 12px; white-space: nowrap; }
  .topbar-right { display: flex; align-items: center; gap: 8px; flex-shrink: 0; }

  .pill {
    display: inline-flex; align-items: center; gap: 5px;
    padding: 3px 9px; border-radius: 999px; font-size: 12px; font-weight: 500;
    border: 1px solid var(--border); background: var(--surface-subtle); color: var(--text-secondary);
  }
  .pill.green { background: var(--green-bg); border-color: #a7f3d0; color: var(--green); }
  .pill.amber { background: var(--amber-bg); border-color: #fde68a; color: var(--amber); }
  .pill.red { background: var(--red-bg); border-color: #fecaca; color: var(--red); }
  .pill.blue { background: var(--blue-bg); border-color: #bfdbfe; color: var(--accent-blue); }
  .pill code { font-family: var(--font-mono); font-size: 11px; }

  .btn {
    display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    padding: 6px 12px; border-radius: 7px; font-size: 13px; font-weight: 500;
    border: 1px solid var(--border-strong); background: var(--surface); color: var(--text);
    cursor: pointer; transition: all 0.14s ease; text-decoration: none;
  }
  .btn:hover { background: var(--surface-subtle); }
  .btn-primary { background: var(--text); border-color: var(--text); color: #fff; }
  .btn-primary:hover { background: #27272a; }
  .btn-feishu { background: #2563eb; border-color: #2563eb; color: #fff; }
  .btn-feishu:hover { background: #1d4ed8; }
  .btn-danger { background: var(--red); border-color: var(--red); color: #fff; }
  .btn-sm { padding: 4px 9px; font-size: 12px; }
  .btn:disabled { opacity: 0.5; cursor: not-allowed; }

  /* 3-Pane Workspace */
  .workspace { flex: 1; display: grid; grid-template-columns: 248px minmax(0, 1fr) 400px; overflow: hidden; }
  @media (max-width: 1180px) {
    .workspace { grid-template-columns: 0 minmax(0, 1fr) 360px; }
    .left-rail { display: none; }
  }

  /* Left rail */
  .left-rail {
    background: var(--surface); border-right: 1px solid var(--border);
    overflow-y: auto; padding: 14px 12px 24px;
    display: flex; flex-direction: column; gap: 18px;
  }
  .rail-section-title {
    font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.06em;
    color: var(--text-muted); margin: 0 0 8px 8px;
  }
  .outline-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 2px; }
  .outline-item {
    display: block; padding: 5px 8px; border-radius: 6px; font-size: 12.5px;
    color: var(--text-secondary); text-decoration: none; cursor: pointer;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .outline-item:hover { background: var(--surface-subtle); color: var(--text); }
  .outline-item.d1 { font-weight: 600; color: var(--text); }
  .outline-item.d2 { padding-left: 18px; font-size: 12px; }
  .outline-item.d3 { padding-left: 28px; font-size: 11.5px; color: var(--text-muted); }

  .file-list { display: flex; flex-direction: column; gap: 4px; }
  .file-link {
    display: flex; align-items: center; justify-content: space-between;
    padding: 6px 8px; border-radius: 6px; font-size: 12px; color: var(--text-secondary);
    text-decoration: none; border: 1px solid transparent;
  }
  .file-link:hover { background: var(--surface-subtle); border-color: var(--border); color: var(--text); }
  .file-ext { font-family: var(--font-mono); font-size: 10px; font-weight: 600; padding: 1px 5px; border-radius: 4px; background: var(--surface-subtle); color: var(--text-muted); text-transform: uppercase; }

  /* Center reader */
  .reader-wrap { overflow-y: auto; padding: 28px 32px 80px; position: relative; }
  .paper {
    max-width: 820px; margin: 0 auto;
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 12px; padding: 40px 48px;
    box-shadow: 0 1px 3px rgba(0,0,0,0.03);
  }
  .paper-hint {
    display: flex; align-items: center; justify-content: space-between;
    padding: 9px 14px; margin-bottom: 24px; border-radius: 8px;
    background: var(--surface-subtle); border: 1px solid var(--border);
    font-size: 12.5px; color: var(--text-secondary);
  }

  .doc-block {
    position: relative; border-radius: 6px; padding: 4px 10px; margin: 4px -10px;
    border-left: 3px solid transparent; transition: background 0.15s, border-color 0.15s;
  }
  .doc-block:hover { background: #fafafa; }
  .doc-block.has-comments { border-left-color: var(--amber); background: #fffdf5; }
  .doc-block.has-blocking { border-left-color: var(--red); background: #fff8f8; }
  .doc-block.flash { animation: pulseHighlight 1.6s ease; }
  @keyframes pulseHighlight {
    0% { background: #dbeafe; }
    100% { background: transparent; }
  }
  .block-actions {
    position: absolute; top: 4px; right: 6px;
    display: flex; align-items: center; gap: 4px; opacity: 0; transition: opacity 0.12s;
  }
  .doc-block:hover .block-actions, .doc-block.has-comments .block-actions { opacity: 1; }
  .block-annotate-btn {
    border: 1px solid var(--border); background: var(--surface); color: var(--text-secondary);
    font-size: 11px; padding: 2px 7px; border-radius: 5px; cursor: pointer;
  }
  .block-annotate-btn:hover { background: var(--text); color: #fff; border-color: var(--text); }
  .block-comment-badge {
    background: var(--amber-bg); border: 1px solid #fcd34d; color: var(--amber);
    font-size: 11px; font-weight: 600; padding: 1px 7px; border-radius: 999px; cursor: pointer;
  }

  .paper h1 { font-size: 22px; margin: 22px 0 10px; padding-bottom: 6px; border-bottom: 1px solid var(--border); }
  .paper h2 { font-size: 17px; margin: 18px 0 8px; }
  .paper h3 { font-size: 15px; margin: 14px 0 6px; }
  .paper h4 { font-size: 14px; margin: 10px 0 4px; color: var(--text-secondary); }
  .paper p { margin: 6px 0; color: #27272a; white-space: pre-wrap; }
  .paper p.caption { text-align: center; font-size: 12.5px; color: var(--text-muted); font-weight: 500; }
  .paper ul, .paper ol { margin: 6px 0; padding-left: 22px; }
  .paper li { margin: 3px 0; }
  .paper pre { background: #18181b; color: #f4f4f5; padding: 12px 14px; border-radius: 8px; overflow-x: auto; font-family: var(--font-mono); font-size: 12px; }
  .paper table { width: 100%; border-collapse: collapse; margin: 10px 0; font-size: 12.5px; }
  .paper th, .paper td { border: 1px solid var(--border); padding: 7px 10px; text-align: left; vertical-align: top; }
  .paper th { background: var(--surface-subtle); font-weight: 600; }
  .paper figure { margin: 12px 0; text-align: center; }
  .paper figure img { max-width: 100%; border-radius: 8px; border: 1px solid var(--border); }
  .paper figcaption { font-size: 12px; color: var(--text-muted); margin-top: 6px; }

  /* Selection popover */
  .selection-popover {
    position: fixed; z-index: 60; display: none;
    background: var(--text); color: #fff; border-radius: 8px;
    padding: 5px 10px; font-size: 12px; font-weight: 500; cursor: pointer;
    box-shadow: 0 8px 24px rgba(0,0,0,0.22); border: 1px solid #3f3f46;
  }
  .selection-popover:hover { background: #2563eb; border-color: #2563eb; }

  /* Right workbench */
  .right-rail {
    background: var(--surface); border-left: 1px solid var(--border);
    display: flex; flex-direction: column; overflow: hidden;
  }
  .tabs {
    display: grid; grid-template-columns: repeat(3, 1fr);
    border-bottom: 1px solid var(--border); background: var(--surface); flex-shrink: 0;
  }
  .tab-btn {
    padding: 11px 8px; border: none; background: none; cursor: pointer;
    font-size: 13px; font-weight: 500; color: var(--text-muted);
    border-bottom: 2px solid transparent; display: flex; align-items: center; justify-content: center; gap: 5px;
  }
  .tab-btn.active { color: var(--text); border-bottom-color: var(--text); font-weight: 600; }
  .tab-count {
    font-size: 11px; padding: 0 6px; border-radius: 999px;
    background: var(--surface-subtle); color: var(--text-secondary);
  }
  .tab-btn.active .tab-count { background: var(--text); color: #fff; }
  .tab-body { flex: 1; overflow-y: auto; padding: 14px; display: flex; flex-direction: column; gap: 12px; }

  /* Cards inside right rail */
  .card {
    border: 1px solid var(--border); border-radius: var(--radius);
    padding: 12px; background: var(--surface); display: flex; flex-direction: column; gap: 8px;
  }
  .card-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; }
  .card-title { font-weight: 600; font-size: 13px; line-height: 1.45; }
  .code-tag { font-family: var(--font-mono); font-size: 11px; font-weight: 600; padding: 2px 6px; border-radius: 4px; background: var(--surface-subtle); border: 1px solid var(--border); }
  .source-box {
    background: var(--surface-subtle); border-radius: 6px; padding: 8px 10px;
    font-size: 12px; color: var(--text-secondary); border-left: 2px solid var(--border-strong);
  }
  .source-box strong { display: block; font-size: 11px; color: var(--text-muted); margin-bottom: 2px; }
  .quote-box {
    font-size: 12px; color: var(--text-secondary); padding: 6px 9px;
    border-left: 2px solid var(--accent-blue); background: var(--blue-bg); border-radius: 4px;
  }
  .filter-bar { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
  .filter-group { display: flex; gap: 4px; }
  .chip {
    border: 1px solid var(--border); background: var(--surface); color: var(--text-secondary);
    padding: 3px 9px; border-radius: 999px; font-size: 12px; cursor: pointer;
  }
  .chip.active { background: var(--text); color: #fff; border-color: var(--text); }

  /* Forms */
  .field { display: flex; flex-direction: column; gap: 4px; }
  .field label { font-size: 12px; font-weight: 500; color: var(--text-secondary); }
  .input, .textarea, .select {
    width: 100%; border: 1px solid var(--border-strong); border-radius: 6px;
    padding: 7px 9px; font-family: inherit; font-size: 13px; background: var(--surface); color: var(--text);
  }
  .textarea { min-height: 74px; resize: vertical; }
  .row { display: flex; gap: 8px; align-items: center; }
  .row > * { flex: 1; }
  .check-row { display: flex; align-items: center; gap: 8px; font-size: 12.5px; color: var(--text-secondary); cursor: pointer; }

  .verdict-grid { display: grid; grid-template-columns: 1fr; gap: 6px; }
  .verdict-option {
    border: 1px solid var(--border); border-radius: 8px; padding: 9px 11px; cursor: pointer;
    display: flex; align-items: center; justify-content: space-between; transition: all 0.12s;
  }
  .verdict-option:hover { border-color: var(--border-strong); background: var(--surface-subtle); }
  .verdict-option.selected { border-color: var(--text); background: var(--surface-subtle); box-shadow: inset 0 0 0 1px var(--text); }

  /* Modals */
  .modal-backdrop {
    position: fixed; inset: 0; background: rgba(9, 9, 11, 0.45);
    display: none; align-items: center; justify-content: center; z-index: 80; padding: 20px;
  }
  .modal-backdrop.open { display: flex; }
  .modal {
    background: var(--surface); border-radius: 12px; border: 1px solid var(--border);
    width: 100%; max-width: 660px; max-height: 90vh; overflow-y: auto;
    box-shadow: 0 20px 60px rgba(0,0,0,0.2);
  }
  .modal-header {
    padding: 16px 20px; border-bottom: 1px solid var(--border);
    display: flex; align-items: center; justify-content: space-between;
  }
  .modal-header h3 { margin: 0; font-size: 15px; }
  .modal-body { padding: 18px 20px; display: flex; flex-direction: column; gap: 14px; }
  .modal-footer { padding: 12px 20px; border-top: 1px solid var(--border); display: flex; justify-content: flex-end; gap: 8px; }

  /* Visual Feishu Card Preview */
  .feishu-card-sim {
    border: 1px solid #d0d7de; border-radius: 10px; overflow: hidden;
    background: #fff; box-shadow: 0 2px 10px rgba(0,0,0,0.06);
  }
  .feishu-card-head { padding: 12px 16px; color: #fff; }
  .feishu-card-head.green { background: linear-gradient(135deg, #059669, #10b981); }
  .feishu-card-head.orange { background: linear-gradient(135deg, #d97706, #f59e0b); }
  .feishu-card-head.red { background: linear-gradient(135deg, #dc2626, #ef4444); }
  .feishu-card-head.blue, .feishu-card-head.wathet { background: linear-gradient(135deg, #2563eb, #3b82f6); }
  .feishu-card-head .fc-title { font-weight: 600; font-size: 14px; }
  .feishu-card-head .fc-sub { font-size: 12px; opacity: 0.9; margin-top: 2px; }
  .feishu-card-body { padding: 14px 16px; display: flex; flex-direction: column; gap: 10px; font-size: 13px; }
  .fc-metrics { display: grid; grid-template-columns: repeat(4, 1fr); gap: 8px; background: #f8fafc; padding: 10px; border-radius: 6px; }
  .fc-metric-label { font-size: 11px; color: #64748b; }
  .fc-metric-val { font-weight: 600; font-size: 13px; margin-top: 2px; }
  .fc-buttons { display: flex; gap: 8px; flex-wrap: wrap; padding-top: 8px; border-top: 1px solid #e2e8f0; }
  .fc-btn { padding: 5px 12px; border-radius: 6px; font-size: 12px; font-weight: 500; border: 1px solid #cbd5e1; background: #fff; color: #1e293b; text-decoration: none; }
  .fc-btn.primary { background: #3370ff; border-color: #3370ff; color: #fff; }

  .toast {
    position: fixed; bottom: 20px; left: 50%; transform: translateX(-50%);
    background: var(--text); color: #fff; padding: 9px 16px; border-radius: 8px;
    font-size: 13px; z-index: 100; display: none; box-shadow: 0 8px 24px rgba(0,0,0,0.2);
  }
  .toast.show { display: block; }
  .muted { color: var(--text-muted); font-size: 12px; }
</style>
</head>
<body>
<div class="app">
  <header class="topbar">
    <div class="brand">
      <span class="brand-mark">AD</span>
      <div style="min-width:0">
        <div class="brand-title" id="top-title">AtomDocs Review</div>
        <div class="brand-sub" id="top-sub">加载中...</div>
      </div>
    </div>
    <div class="topbar-right">
      <span class="pill" id="pill-gate">门禁</span>
      <span class="pill" id="pill-review">审校</span>
      <span class="pill" id="pill-fp"><code id="fp-code">sha256</code></span>
      <button class="btn btn-feishu btn-sm" id="btn-open-feishu">飞书卡片预览 / 推送</button>
    </div>
  </header>

  <div class="workspace">
    <aside class="left-rail">
      <div>
        <div class="rail-section-title">文档目录</div>
        <ul class="outline-list" id="outline-list"></ul>
      </div>
      <div>
        <div class="rail-section-title">交付产物 (dist/)</div>
        <div class="file-list" id="artifact-list"></div>
      </div>
      <div>
        <div class="rail-section-title">原始依据 (inputs/)</div>
        <div class="file-list" id="input-list"></div>
      </div>
    </aside>

    <main class="reader-wrap" id="reader-wrap">
      <article class="paper">
        <div class="paper-hint">
          <span>💡 选中任意正文即可<strong>划词批注</strong>，或点击段落右侧 <strong>+ 批注</strong>；批注直接回写 Git 供 ADE 自动修模。</span>
          <span class="muted" id="paper-stats"></span>
        </div>
        <div id="doc-content">加载文档中...</div>
      </article>
    </main>

    <aside class="right-rail">
      <div class="tabs">
        <button class="tab-btn active" data-tab="decisions">冲突裁决 <span class="tab-count" id="cnt-decisions">0</span></button>
        <button class="tab-btn" data-tab="comments">批注意见 <span class="tab-count" id="cnt-comments">0</span></button>
        <button class="tab-btn" data-tab="signoff">签认回执</button>
      </div>
      <div class="tab-body" id="tab-body"></div>
    </aside>
  </div>
</div>

<!-- Floating Selection Popover -->
<button class="selection-popover" id="selection-popover">💬 划词批注</button>

<!-- Add Annotation Modal -->
<div class="modal-backdrop" id="comment-modal">
  <div class="modal" style="max-width:520px">
    <div class="modal-header">
      <h3>添加审阅批注</h3>
      <button class="btn btn-sm" onclick="closeModal('comment-modal')">关闭</button>
    </div>
    <div class="modal-body">
      <div class="field">
        <label>位置</label>
        <input class="input" id="cm-location" />
      </div>
      <div class="field" id="cm-quote-wrap">
        <label>引用原文</label>
        <textarea class="textarea" id="cm-quote" style="min-height:52px"></textarea>
      </div>
      <div class="row">
        <div class="field">
          <label>严重级别</label>
          <select class="select" id="cm-severity">
            <option value="blocking">阻断 (blocking)</option>
            <option value="major" selected>重要 (major)</option>
            <option value="minor">一般 (minor)</option>
            <option value="suggestion">建议 (suggestion)</option>
          </select>
        </div>
        <div class="field">
          <label>审校维度</label>
          <select class="select" id="cm-dimension">
            <option value="grounding">事实溯源 (grounding)</option>
            <option value="numerical">投资与数值 (numerical)</option>
            <option value="style">公文语言 (style)</option>
            <option value="completeness">章节完整性 (completeness)</option>
            <option value="compliance">合规与冲突 (compliance)</option>
          </select>
        </div>
      </div>
      <div class="field">
        <label>批注意见 *</label>
        <textarea class="textarea" id="cm-text" placeholder="说明具体问题或修改要求，ADE 将直接读取此条目定点修订..."></textarea>
      </div>
      <div class="field">
        <label>修改建议（可选）</label>
        <input class="input" id="cm-rec" placeholder="如：统一按 234.89 万元精确口径披露并加注" />
      </div>
      <div class="field">
        <label>批注人</label>
        <input class="input" id="cm-author" placeholder="如：张总工" />
      </div>
    </div>
    <div class="modal-footer">
      <button class="btn" onclick="closeModal('comment-modal')">取消</button>
      <button class="btn btn-primary" id="cm-submit">保存批注到 Git</button>
    </div>
  </div>
</div>

<!-- Feishu Card Preview & Push Modal -->
<div class="modal-backdrop" id="feishu-modal">
  <div class="modal">
    <div class="modal-header">
      <h3>飞书交互卡片 2.0 · 预览与推送</h3>
      <button class="btn btn-sm" onclick="closeModal('feishu-modal')">关闭</button>
    </div>
    <div class="modal-body">
      <div id="feishu-visual-preview"></div>
      <details>
        <summary class="muted" style="cursor:pointer">查看原始飞书 Card JSON 2.0 载荷</summary>
        <pre id="feishu-raw-json" style="background:#18181b;color:#e4e4e7;padding:12px;border-radius:8px;overflow:auto;max-height:220px;font-size:11px;margin-top:8px"></pre>
      </details>
      <div class="field">
        <label>飞书自定义机器人 Webhook URL <span class="muted" id="fs-env-hint"></span></label>
        <input class="input" id="fs-webhook" placeholder="https://open.feishu.cn/open-apis/bot/v2/hook/..." />
      </div>
      <div class="row">
        <div class="field">
          <label>签名校验 Secret（可选）</label>
          <input class="input" id="fs-secret" type="password" placeholder="若机器人开启了签名校验请填写" />
        </div>
        <div class="field">
          <label>通知类型</label>
          <select class="select" id="fs-event">
            <option value="build">审阅通知 (build)</option>
            <option value="review_updated">批注与裁决更新 (review_updated)</option>
            <option value="approved">定稿签认通过 (approved)</option>
            <option value="changes_requested">审校退回修改 (changes_requested)</option>
          </select>
        </div>
      </div>
      <div class="field">
        <label>补充说明（可选）</label>
        <input class="input" id="fs-note" placeholder="如：请造价工程师重点复核 CONF-002 与 CONF-003" />
      </div>
    </div>
    <div class="modal-footer">
      <button class="btn" id="fs-copy-json">复制 Card JSON</button>
      <button class="btn btn-feishu" id="fs-send-btn">立即推送到飞书群</button>
    </div>
  </div>
</div>

<div class="toast" id="toast"></div>

<script>
const STATIC_STATE = __ATOMDOCS_STATIC_STATE__;
let STATE = null;
let ACTIVE_TAB = "decisions";
let DECISION_FILTER = "pending";
let COMMENT_FILTER = "open";
let PENDING_COMMENT_CTX = { block_id: "", location: "", quote: "" };
let SELECTED_VERDICT = "approved_with_notes";

const REVIEW_ZH = {
  approved: "已批准定稿",
  approved_with_notes: "附注放行",
  changes_requested: "退回修改",
  stale: "签收过期",
  missing: "待审校",
  invalid: "签收异常",
};
const SEV_ZH = { blocking: "阻断", major: "重要", minor: "一般", suggestion: "建议" };
const SEV_CLASS = { blocking: "red", major: "amber", minor: "blue", suggestion: "" };

function esc(str) {
  return String(str ?? "").replace(/[&<>"']/g, s => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[s]));
}

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => el.classList.remove("show"), 2800);
}

function openModal(id) { document.getElementById(id).classList.add("open"); }
function closeModal(id) { document.getElementById(id).classList.remove("open"); }

async function loadState() {
  if (STATIC_STATE) {
    STATE = STATIC_STATE;
    renderAll();
    return;
  }
  const resp = await fetch("/api/state");
  if (!resp.ok) throw new Error("加载状态失败");
  STATE = await resp.json();
  renderAll();
}

function renderAll() {
  const s = STATE.summary;
  document.title = `AtomDocs Review · ${s.project_title}`;
  document.getElementById("top-title").textContent = s.project_title;
  document.getElementById("top-sub").textContent = `${s.draft_title} (${s.draft_id})` + (s.git.branch ? ` · ${s.git.branch}@${s.git.commit}` : "");

  const gatePill = document.getElementById("pill-gate");
  gatePill.className = "pill " + (s.validation.passed ? "green" : "red");
  gatePill.textContent = s.validation.passed ? `门禁通过 (${s.validation.policy_total || "OK"})` : "门禁失败";

  const revPill = document.getElementById("pill-review");
  const rs = s.review.status;
  revPill.className = "pill " + (rs === "approved" ? "green" : rs === "approved_with_notes" ? "blue" : rs === "changes_requested" ? "red" : "amber");
  revPill.textContent = REVIEW_ZH[rs] || rs;

  document.getElementById("fp-code").textContent = s.content_fingerprint.replace("sha256:", "").slice(0, 12);
  document.getElementById("paper-stats").textContent = `${s.stats.chapter_count} 章 · ${s.stats.total_chars.toLocaleString()} 字 · ${s.stats.table_count} 表 · ${s.stats.media_count} 图`;

  const pendingDecisions = STATE.decisions.filter(d => d.status !== "resolved").length;
  const openComments = STATE.comments.filter(c => c.status === "open").length;
  document.getElementById("cnt-decisions").textContent = pendingDecisions;
  document.getElementById("cnt-comments").textContent = openComments;

  renderLeftRail();
  renderDocument();
  renderRightTab();
}

function renderLeftRail() {
  const ol = document.getElementById("outline-list");
  ol.innerHTML = STATE.outline.filter(o => o.depth <= 2).map(o => `
    <li><a class="outline-item d${o.depth}" onclick="jumpToBlock('${esc(o.id)}')">${esc(o.title)}</a></li>
  `).join("");

  const artEl = document.getElementById("artifact-list");
  const arts = STATE.summary.artifacts || [];
  artEl.innerHTML = arts.length ? arts.map(a => `
    <a class="file-link" href="${STATE.static_mode ? "#" : `/artifacts/${encodeURIComponent(a.name)}`}" target="_blank">
      <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(a.name)}</span>
      <span class="file-ext">${esc(a.ext)}</span>
    </a>
  `).join("") : '<div class="muted" style="padding:4px 8px">暂无已构建产物</div>';

  const inpEl = document.getElementById("input-list");
  const inputs = STATE.input_files || [];
  inpEl.innerHTML = inputs.length ? inputs.map(p => {
    const name = p.split("/").pop();
    const rel = p.replace(/^inputs\//, "");
    return `<a class="file-link" href="${STATE.static_mode ? "#" : `/inputs/${encodeURIComponent(rel)}`}" target="_blank" title="${esc(p)}">
      <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(name)}</span>
      <span class="file-ext">${esc((name.split(".").pop() || "FILE").slice(0,4))}</span>
    </a>`;
  }).join("") : '<div class="muted" style="padding:4px 8px">无 inputs/ 原件</div>';
}

function renderDocument() {
  const commentsByBlock = {};
  for (const c of STATE.comments) {
    if (c.status !== "open" || !c.block_id) continue;
    (commentsByBlock[c.block_id] ||= []).push(c);
  }

  const html = STATE.blocks.map(b => {
    const bComments = commentsByBlock[b.id] || [];
    const hasBlocking = bComments.some(c => c.severity === "blocking");
    const cls = ["doc-block", bComments.length ? "has-comments" : "", hasBlocking ? "has-blocking" : ""].filter(Boolean).join(" ");
    const badge = bComments.length ? `<button class="block-comment-badge" onclick="switchTab('comments')">${bComments.length} 条批注</button>` : "";
    const actions = `<div class="block-actions">${badge}<button class="block-annotate-btn" onclick="openBlockAnnotate('${esc(b.id)}')">+ 批注</button></div>`;

    let inner = "";
    if (b.kind === "heading") {
      const lvl = Math.min(Math.max(b.depth || 1, 1), 4);
      inner = `<h${lvl}>${esc(b.text)}</h${lvl}>`;
    } else if (b.kind === "paragraph") {
      inner = `<p class="${b.role === "caption" ? "caption" : ""}">${esc(b.text)}</p>`;
    } else if (b.kind === "unordered_list") {
      inner = `<ul>${b.items.map(it => `<li>${esc(it)}</li>`).join("")}</ul>`;
    } else if (b.kind === "ordered_list") {
      inner = `<ol>${b.items.map(it => `<li>${esc(it)}</li>`).join("")}</ol>`;
    } else if (b.kind === "code") {
      inner = `<pre><code>${esc(b.text)}</code></pre>`;
    } else if (b.kind === "table") {
      const rows = b.rows || [];
      const head = rows[0] ? `<thead><tr>${rows[0].map(c => `<th>${esc(c)}</th>`).join("")}</tr></thead>` : "";
      const body = rows.slice(1).map(r => `<tr>${r.map(c => `<td>${esc(c)}</td>`).join("")}</tr>`).join("");
      inner = `<div style="overflow-x:auto"><table>${head}<tbody>${body}</tbody></table></div>`;
    } else if (b.kind === "media") {
      const src = b.media_rel && !STATE.static_mode ? `/project-files/${b.media_rel.split("/").map(encodeURIComponent).join("/")}` : "";
      inner = `<figure>${src ? `<img src="${src}" alt="${esc(b.alt_text)}" />` : `<div class="muted">[图件: ${esc(b.alt_text || b.media_rel)}]</div>`}<figcaption>${esc(b.alt_text || "")}</figcaption></figure>`;
    }
    return `<div class="${cls}" data-block-id="${esc(b.id)}" data-chapter="${esc(b.chapter)}">${actions}${inner}</div>`;
  }).join("");

  document.getElementById("doc-content").innerHTML = html;
}

function jumpToBlock(blockId) {
  const el = document.querySelector(`[data-block-id="${CSS.escape(blockId)}"]`);
  if (!el) return;
  el.scrollIntoView({ behavior: "smooth", block: "center" });
  el.classList.remove("flash");
  void el.offsetWidth;
  el.classList.add("flash");
}

function switchTab(tab) {
  ACTIVE_TAB = tab;
  document.querySelectorAll(".tab-btn").forEach(b => b.classList.toggle("active", b.dataset.tab === tab));
  renderRightTab();
}

function renderRightTab() {
  const body = document.getElementById("tab-body");
  if (ACTIVE_TAB === "decisions") {
    renderDecisionsTab(body);
  } else if (ACTIVE_TAB === "comments") {
    renderCommentsTab(body);
  } else {
    renderSignoffTab(body);
  }
}

function renderDecisionsTab(container) {
  const all = STATE.decisions || [];
  const filtered = DECISION_FILTER === "pending" ? all.filter(d => d.status !== "resolved") : all;
  const savedAuthor = localStorage.getItem("atomdocs_reviewer_name") || "张总工";

  container.innerHTML = `
    <div class="filter-bar">
      <div class="filter-group">
        <button class="chip ${DECISION_FILTER === "pending" ? "active" : ""}" onclick="DECISION_FILTER='pending';renderRightTab()">待裁决 (${all.filter(d=>d.status!=='resolved').length})</button>
        <button class="chip ${DECISION_FILTER === "all" ? "active" : ""}" onclick="DECISION_FILTER='all';renderRightTab()">全部 (${all.length})</button>
      </div>
    </div>
    ${filtered.length ? filtered.map(d => {
      const resolved = d.status === "resolved";
      return `
        <div class="card">
          <div class="card-head">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
              <span class="code-tag">${esc(d.code)}</span>
              <span class="pill ${resolved ? "green" : "amber"}">${resolved ? "已裁决" : "待裁决"}</span>
            </div>
          </div>
          <div class="card-title">${esc(d.title)}</div>
          ${d.source_a ? `<div class="source-box"><strong>来源 A</strong>${esc(d.source_a)}</div>` : ""}
          ${d.source_b ? `<div class="source-box"><strong>来源 B</strong>${esc(d.source_b)}</div>` : ""}
          ${d.impact ? `<div class="muted"><strong>影响：</strong>${esc(d.impact)}</div>` : ""}
          ${d.recommendation ? `<div class="muted"><strong>建议：</strong>${esc(d.recommendation)}</div>` : ""}
          ${resolved ? `<div class="quote-box"><strong>裁决结果（${esc(d.decided_by || "已定稿")}）：</strong>${esc(d.resolution_note)}</div>` : ""}
          <details ${resolved ? "" : "open"}>
            <summary class="muted" style="cursor:pointer;font-weight:500">${resolved ? "修改裁决口径" : "⚡ 立即裁决此冲突"}</summary>
            <div style="display:flex;flex-direction:column;gap:8px;margin-top:8px">
              <div class="filter-group" style="flex-wrap:wrap">
                <button class="chip" onclick="prefillDecision('${esc(d.code)}', 'A')">采纳来源 A</button>
                <button class="chip" onclick="prefillDecision('${esc(d.code)}', 'B')">采纳来源 B</button>
                <button class="chip" onclick="prefillDecision('${esc(d.code)}', 'REC')">按建议口径定稿</button>
              </div>
              <textarea class="textarea" id="dec-note-${esc(d.code)}" style="min-height:60px" placeholder="输入最终裁决口径与说明...">${esc(d.resolution_note || "")}</textarea>
              <div class="row">
                <input class="input" id="dec-by-${esc(d.code)}" value="${esc(d.decided_by || savedAuthor)}" placeholder="裁决人" />
                <button class="btn btn-primary btn-sm" style="flex:0 0 auto" onclick="submitDecision('${esc(d.code)}')">保存裁决</button>
              </div>
            </div>
          </details>
        </div>
      `;
    }).join("") : '<div class="muted" style="text-align:center;padding:30px 10px">🎉 当前所有冲突项均已裁决闭环</div>'}
  `;
}

function prefillDecision(code, mode) {
  const d = STATE.decisions.find(x => x.code === code);
  if (!d) return;
  const ta = document.getElementById(`dec-note-${code}`);
  if (mode === "A") ta.value = `经人工复核，采纳来源 A 口径：${(d.source_a || "").slice(0, 120)}`;
  if (mode === "B") ta.value = `经人工复核，采纳来源 B 口径：${(d.source_b || "").slice(0, 120)}`;
  if (mode === "REC") ta.value = `按建议口径确认定稿：${d.recommendation || ""}`;
}

async function submitDecision(code) {
  if (STATE.static_mode) { toast("静态只读导出模式不支持直接写回，请使用 atomdocs review serve"); return; }
  const note = document.getElementById(`dec-note-${code}`).value.trim();
  const by = document.getElementById(`dec-by-${code}`).value.trim();
  if (!note || !by) { toast("请填写裁决说明和裁决人"); return; }
  localStorage.setItem("atomdocs_reviewer_name", by);
  const resp = await fetch(`/api/decisions/${encodeURIComponent(code)}/resolve`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ status: "resolved", resolution_note: note, decided_by: by }),
  });
  const data = await resp.json();
  if (!resp.ok) { toast(data.error || "保存失败"); return; }
  toast(`已保存 ${code} 裁决至 data/decisions.json`);
  await loadState();
}

function renderCommentsTab(container) {
  const human = STATE.comments || [];
  const shown = COMMENT_FILTER === "open" ? human.filter(c => c.status === "open") : human;
  const agentFindings = (STATE.verdict_doc && STATE.verdict_doc.findings ? STATE.verdict_doc.findings : []).filter(f => !String(f.id || "").startsWith("CMT-"));

  container.innerHTML = `
    <div class="filter-bar">
      <div class="filter-group">
        <button class="chip ${COMMENT_FILTER === "open" ? "active" : ""}" onclick="COMMENT_FILTER='open';renderRightTab()">未闭环 (${human.filter(c=>c.status==='open').length})</button>
        <button class="chip ${COMMENT_FILTER === "all" ? "active" : ""}" onclick="COMMENT_FILTER='all';renderRightTab()">全部人工批注 (${human.length})</button>
      </div>
      <button class="btn btn-sm" onclick="openGlobalAnnotate()">+ 全局批注</button>
    </div>
    ${shown.length ? shown.map(c => `
      <div class="card">
        <div class="card-head">
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
            <span class="code-tag">${esc(c.id)}</span>
            <span class="pill ${SEV_CLASS[c.severity] || ""}">${SEV_ZH[c.severity] || c.severity}</span>
            <span class="pill ${c.status === "resolved" ? "green" : ""}">${c.status === "resolved" ? "已闭环" : "待修改"}</span>
          </div>
          <span class="muted">${esc(c.author)}</span>
        </div>
        <div class="muted">${esc(c.location)}</div>
        ${c.quote ? `<div class="quote-box">“${esc(c.quote)}”</div>` : ""}
        <div style="font-size:13px">${esc(c.comment)}</div>
        ${c.recommendation ? `<div class="muted"><strong>建议：</strong>${esc(c.recommendation)}</div>` : ""}
        <div style="display:flex;gap:6px;flex-wrap:wrap">
          ${c.block_id ? `<button class="btn btn-sm" onclick="jumpToBlock('${esc(c.block_id)}')">定位原文</button>` : ""}
          <button class="btn btn-sm" onclick="toggleCommentStatus('${esc(c.id)}', '${c.status === "open" ? "resolved" : "open"}')">${c.status === "open" ? "标记已闭环" : "重新打开"}</button>
          <button class="btn btn-sm" onclick="removeComment('${esc(c.id)}')">删除</button>
        </div>
      </div>
    `).join("") : '<div class="muted" style="text-align:center;padding:22px 10px">暂无符合条件的人工批注。<br/>选中左侧正文即可划词批注。</div>'}

    ${agentFindings.length ? `
      <details style="margin-top:6px">
        <summary class="muted" style="cursor:pointer;font-weight:600">历史独立审校意见（${agentFindings.length} 条）</summary>
        <div style="display:flex;flex-direction:column;gap:8px;margin-top:8px">
          ${agentFindings.map(f => `
            <div class="card" style="background:var(--surface-subtle)">
              <div class="card-head">
                <span class="code-tag">${esc(f.id)}</span>
                <span class="pill ${f.status === "resolved" ? "green" : "amber"}">${f.status === "resolved" ? "已整改" : "待关注"}</span>
              </div>
              <div class="muted">${esc(f.location)}</div>
              <div style="font-size:12.5px">${esc(f.issue)}</div>
            </div>
          `).join("")}
        </div>
      </details>
    ` : ""}
  `;
}

function renderSignoffTab(container) {
  const s = STATE.summary;
  const savedName = localStorage.getItem("atomdocs_reviewer_name") || "张总工";
  const savedRole = localStorage.getItem("atomdocs_reviewer_role") || "可研审校总工";
  const openBlocking = STATE.comments.filter(c => c.status === "open" && c.severity === "blocking").length;
  const openAll = STATE.comments.filter(c => c.status === "open").length;
  if (openBlocking > 0) SELECTED_VERDICT = "changes_requested";

  const defaultSummary = SELECTED_VERDICT === "changes_requested"
    ? `人工审校提出 ${openAll} 条未闭环批注（含 ${openBlocking} 条阻断项），请 ADE 按 data/review-comments.json 定点修订后重编送审。`
    : `人工复核确认正文数据、跨文档冲突台账与交付版式符合送审要求（待决冲突 ${s.decisions.pending} 项，未闭环批注 ${openAll} 条），予以放行。`;

  container.innerHTML = `
    <div class="card">
      <div class="card-title">当前签收状态</div>
      <div class="muted">${esc(s.review.message)}</div>
      <div class="muted">内容指纹：<code>${esc(s.content_fingerprint.slice(0, 24))}...</code></div>
    </div>

    <div class="field">
      <label>审校人姓名</label>
      <input class="input" id="so-name" value="${esc(savedName)}" />
    </div>
    <div class="field">
      <label>审校角色</label>
      <input class="input" id="so-role" value="${esc(savedRole)}" />
    </div>

    <div class="field">
      <label>签认结论</label>
      <div class="verdict-grid">
        <div class="verdict-option ${SELECTED_VERDICT === "approved" ? "selected" : ""}" onclick="SELECTED_VERDICT='approved';renderRightTab()">
          <div><strong>✅ 批准定稿</strong><div class="muted">无阻断问题，放行正式交付</div></div>
          <span class="pill green">approved</span>
        </div>
        <div class="verdict-option ${SELECTED_VERDICT === "approved_with_notes" ? "selected" : ""}" onclick="SELECTED_VERDICT='approved_with_notes';renderRightTab()">
          <div><strong>📝 附注放行</strong><div class="muted">允许放行，保留非阻断建议</div></div>
          <span class="pill blue">approved_with_notes</span>
        </div>
        <div class="verdict-option ${SELECTED_VERDICT === "changes_requested" ? "selected" : ""}" onclick="SELECTED_VERDICT='changes_requested';renderRightTab()">
          <div><strong>🔁 退回修改</strong><div class="muted">阻断打包，驱动 ADE 按批注修模</div></div>
          <span class="pill red">changes_requested</span>
        </div>
      </div>
    </div>

    <div class="field">
      <label>总评摘要 *</label>
      <textarea class="textarea" id="so-summary">${esc(defaultSummary)}</textarea>
    </div>

    <label class="check-row"><input type="checkbox" id="so-merge" checked /> 将当前人工批注合并写入 data/review-verdict.json</label>
    <label class="check-row"><input type="checkbox" id="so-commit" /> 自动提交 Git Commit（仅提交审阅数据文件）</label>
    <label class="check-row"><input type="checkbox" id="so-notify" ${STATE.feishu.webhook_configured ? "checked" : ""} /> 提交后同步推送飞书状态更新卡片 ${STATE.feishu.webhook_configured ? "" : "(需先在飞书弹窗配置 Webhook)"}</label>

    <button class="btn btn-primary" onclick="submitVerdict()" style="width:100%;padding:9px">提交审校签认</button>
  `;
}

async function submitVerdict() {
  if (STATE.static_mode) { toast("静态只读导出模式不支持签认写回"); return; }
  const reviewer_name = document.getElementById("so-name").value.trim();
  const reviewer_role = document.getElementById("so-role").value.trim();
  const summary = document.getElementById("so-summary").value.trim();
  const merge_comments = document.getElementById("so-merge").checked;
  const auto_commit = document.getElementById("so-commit").checked;
  const notify_feishu = document.getElementById("so-notify").checked;
  const webhook_url = localStorage.getItem("atomdocs_feishu_webhook") || "";
  const secret = localStorage.getItem("atomdocs_feishu_secret") || "";

  localStorage.setItem("atomdocs_reviewer_name", reviewer_name);
  localStorage.setItem("atomdocs_reviewer_role", reviewer_role);

  const resp = await fetch("/api/verdict", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      reviewer_name, reviewer_role, verdict: SELECTED_VERDICT,
      summary, merge_comments, auto_commit, notify_feishu,
      webhook_url, secret,
    }),
  });
  const data = await resp.json();
  if (!resp.ok) { toast(data.error || "签认失败"); return; }
  let msg = `签认已写入 data/review-verdict.json (${SELECTED_VERDICT})`;
  if (data.git && data.git.committed) msg += ` · Git ${data.git.commit}`;
  if (data.notification && data.notification.delivery && data.notification.delivery.delivered) msg += " · 已推送飞书";
  toast(msg);
  await loadState();
}

function openBlockAnnotate(blockId) {
  const b = STATE.blocks.find(x => x.id === blockId);
  const textSnippet = b ? (b.text || (b.items && b.items[0]) || (b.rows && b.rows[0] && b.rows[0].join(" | ")) || "").slice(0, 120) : "";
  PENDING_COMMENT_CTX = {
    block_id: blockId,
    location: b ? `${b.chapter} · #${b.id}` : `#${blockId}`,
    quote: textSnippet,
  };
  openCommentModal();
}

function openGlobalAnnotate() {
  PENDING_COMMENT_CTX = { block_id: "", location: `${STATE.summary.draft_title} · 全文`, quote: "" };
  openCommentModal();
}

function openCommentModal() {
  document.getElementById("cm-location").value = PENDING_COMMENT_CTX.location;
  document.getElementById("cm-quote").value = PENDING_COMMENT_CTX.quote;
  document.getElementById("cm-text").value = "";
  document.getElementById("cm-rec").value = "";
  document.getElementById("cm-author").value = localStorage.getItem("atomdocs_reviewer_name") || "张总工";
  openModal("comment-modal");
  setTimeout(() => document.getElementById("cm-text").focus(), 50);
}

document.getElementById("cm-submit").addEventListener("click", async () => {
  if (STATE.static_mode) { toast("静态模式不支持保存，请运行 atomdocs review serve"); return; }
  const payload = {
    block_id: PENDING_COMMENT_CTX.block_id,
    location: document.getElementById("cm-location").value.trim(),
    quote: document.getElementById("cm-quote").value.trim(),
    severity: document.getElementById("cm-severity").value,
    dimension: document.getElementById("cm-dimension").value,
    comment: document.getElementById("cm-text").value.trim(),
    recommendation: document.getElementById("cm-rec").value.trim(),
    author: document.getElementById("cm-author").value.trim() || "审校专家",
  };
  if (!payload.comment) { toast("请输入批注意见"); return; }
  localStorage.setItem("atomdocs_reviewer_name", payload.author);
  const resp = await fetch("/api/comments", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await resp.json();
  if (!resp.ok) { toast(data.error || "保存失败"); return; }
  closeModal("comment-modal");
  toast(`批注 ${data.comment.id} 已保存到 data/review-comments.json`);
  ACTIVE_TAB = "comments";
  await loadState();
});

async function toggleCommentStatus(id, status) {
  if (STATE.static_mode) return;
  const resp = await fetch(`/api/comments/${encodeURIComponent(id)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ status }),
  });
  if (resp.ok) { toast(`已更新 ${id} 为 ${status}`); await loadState(); }
}

async function removeComment(id) {
  if (STATE.static_mode) return;
  const resp = await fetch(`/api/comments/${encodeURIComponent(id)}`, { method: "DELETE" });
  if (resp.ok) { toast(`已删除批注 ${id}`); await loadState(); }
}

// Inline text selection popover
const popover = document.getElementById("selection-popover");
document.getElementById("reader-wrap").addEventListener("mouseup", () => {
  const sel = window.getSelection();
  const text = sel ? sel.toString().trim() : "";
  if (!text || text.length < 2) { popover.style.display = "none"; return; }
  const anchorNode = sel.anchorNode && (sel.anchorNode.nodeType === 1 ? sel.anchorNode : sel.anchorNode.parentElement);
  const blockEl = anchorNode ? anchorNode.closest(".doc-block") : null;
  if (!blockEl) { popover.style.display = "none"; return; }
  const rect = sel.getRangeAt(0).getBoundingClientRect();
  PENDING_COMMENT_CTX = {
    block_id: blockEl.dataset.blockId || "",
    location: `${blockEl.dataset.chapter || ""} · #${blockEl.dataset.blockId || ""}`,
    quote: text.slice(0, 240),
  };
  popover.style.left = `${Math.max(12, Math.min(window.innerWidth - 130, rect.left + rect.width / 2 - 52))}px`;
  popover.style.top = `${Math.max(60, rect.top - 38)}px`;
  popover.style.display = "block";
});
popover.addEventListener("mousedown", e => {
  e.preventDefault();
  popover.style.display = "none";
  openCommentModal();
});

// Tabs
document.querySelectorAll(".tab-btn").forEach(btn => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

// Feishu Modal
function renderFeishuModal() {
  const payload = STATE.feishu.preview_payload;
  const card = payload.card;
  const header = card.header;
  const s = STATE.summary;
  const tpl = header.template || "blue";
  const pendingHtml = (s.decisions.pending_items || []).slice(0, 5).map(d => `<li><code>${esc(d.code)}</code> ${esc(d.title)}</li>`).join("");
  const openCmtHtml = (s.comments.open_items || []).slice(0, 5).map(c => `<li><strong>[${SEV_ZH[c.severity] || c.severity}] ${esc(c.id)}</strong> ${esc(c.location)}：${esc(c.comment)}</li>`).join("");

  document.getElementById("feishu-visual-preview").innerHTML = `
    <div class="feishu-card-sim">
      <div class="feishu-card-head ${esc(tpl)}">
        <div class="fc-title">${esc(header.title.content)}</div>
        <div class="fc-sub">${esc(header.subtitle.content)}</div>
      </div>
      <div class="feishu-card-body">
        <div class="fc-metrics">
          <div><div class="fc-metric-label">校验门禁</div><div class="fc-metric-val" style="color:${s.validation.passed ? "#059669":"#dc2626"}">${s.validation.passed ? "通过" : "失败"}</div></div>
          <div><div class="fc-metric-label">审校状态</div><div class="fc-metric-val">${REVIEW_ZH[s.review.status] || s.review.status}</div></div>
          <div><div class="fc-metric-label">冲突台账</div><div class="fc-metric-val" style="color:${s.decisions.pending ? "#d97706":"#059669"}">${s.decisions.pending} / ${s.decisions.total} 待决</div></div>
          <div><div class="fc-metric-label">人工批注</div><div class="fc-metric-val" style="color:${s.comments.open ? "#dc2626":"#059669"}">${s.comments.open} 条未闭环</div></div>
        </div>
        ${pendingHtml ? `<div><strong>待裁决跨文档冲突</strong><ul style="margin:4px 0 0;padding-left:18px;font-size:12px">${pendingHtml}</ul></div>` : ""}
        ${openCmtHtml ? `<div><strong>待处理人工批注</strong><ul style="margin:4px 0 0;padding-left:18px;font-size:12px">${openCmtHtml}</ul></div>` : ""}
        <div class="fc-buttons">
          <span class="fc-btn primary">进入在线审阅与批注</span>
          <span class="fc-btn">下载正式 DOCX</span>
          ${s.git.repo_url ? `<span class="fc-btn">查看 Git 仓库</span>` : ""}
        </div>
      </div>
    </div>
  `;
  document.getElementById("feishu-raw-json").textContent = JSON.stringify(payload, null, 2);
  document.getElementById("fs-env-hint").textContent = STATE.feishu.webhook_configured ? "（环境变量已配置，留空将直接使用默认 Webhook）" : "（填入飞书群自定义机器人 Webhook 即可真发）";
  document.getElementById("fs-webhook").value = localStorage.getItem("atomdocs_feishu_webhook") || "";
  document.getElementById("fs-secret").value = localStorage.getItem("atomdocs_feishu_secret") || "";
}

document.getElementById("btn-open-feishu").addEventListener("click", () => {
  renderFeishuModal();
  openModal("feishu-modal");
});

document.getElementById("fs-copy-json").addEventListener("click", async () => {
  await navigator.clipboard.writeText(JSON.stringify(STATE.feishu.preview_payload, null, 2));
  toast("已复制飞书 Card JSON 2.0");
});

document.getElementById("fs-send-btn").addEventListener("click", async () => {
  if (STATE.static_mode) { toast("静态模式无法发送请求，请运行 atomdocs review serve"); return; }
  const webhook_url = document.getElementById("fs-webhook").value.trim();
  const secret = document.getElementById("fs-secret").value.trim();
  const event = document.getElementById("fs-event").value;
  const note = document.getElementById("fs-note").value.trim();
  if (webhook_url) localStorage.setItem("atomdocs_feishu_webhook", webhook_url);
  if (secret) localStorage.setItem("atomdocs_feishu_secret", secret);

  const btn = document.getElementById("fs-send-btn");
  btn.disabled = true;
  btn.textContent = "推送中...";
  try {
    const resp = await fetch("/api/notify/feishu", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ webhook_url, secret, event, note, dry_run: false, remember_webhook: true }),
    });
    const data = await resp.json();
    if (!resp.ok) { toast(data.error || "推送失败"); return; }
    toast("✅ 飞书卡片推送成功！");
    closeModal("feishu-modal");
  } finally {
    btn.disabled = false;
    btn.textContent = "立即推送到飞书群";
  }
});

loadState().catch(err => {
  document.getElementById("doc-content").textContent = "加载失败：" + err.message;
});
</script>
</body>
</html>
"""
