"""Unified notification summary & channel adapters (Feishu Interactive Card 2.0)."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import time
from typing import Any, Literal, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from contextlib import redirect_stderr, redirect_stdout

from atomdocs import prepare_review_packet
from .review_store import (
    detect_git_metadata,
    load_decisions,
    load_review_comments,
)


NotifyEvent = Literal["build", "review_updated", "approved", "changes_requested"]
SUPPORTED_CHANNELS = ("feishu",)


@dataclass(frozen=True, slots=True)
class ReviewNotificationSummary:
    project_root: Path
    project_name: str
    project_title: str
    draft_id: str
    draft_title: str
    content_fingerprint: str
    validation_passed: bool
    policy_total: int
    policy_failed: int
    review_status: str
    review_passed: bool
    review_message: str
    reviewer_label: str
    open_blocking: tuple[str, ...]
    open_major: tuple[str, ...]
    decisions_total: int
    decisions_pending: int
    pending_decisions: tuple[dict[str, Any], ...]
    human_comments_total: int
    human_comments_open: int
    open_comments: tuple[dict[str, Any], ...]
    chapter_count: int
    table_count: int
    media_count: int
    total_chars: int
    artifacts: tuple[dict[str, Any], ...]
    git_branch: str
    git_commit: str
    repo_url: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "project": str(self.project_root),
            "project_name": self.project_name,
            "project_title": self.project_title,
            "draft_id": self.draft_id,
            "draft_title": self.draft_title,
            "content_fingerprint": self.content_fingerprint,
            "validation": {
                "passed": self.validation_passed,
                "policy_total": self.policy_total,
                "policy_failed": self.policy_failed,
            },
            "review": {
                "status": self.review_status,
                "passed": self.review_passed,
                "message": self.review_message,
                "reviewer": self.reviewer_label,
                "open_blocking": list(self.open_blocking),
                "open_major": list(self.open_major),
            },
            "decisions": {
                "total": self.decisions_total,
                "pending": self.decisions_pending,
                "pending_items": list(self.pending_decisions),
            },
            "comments": {
                "total": self.human_comments_total,
                "open": self.human_comments_open,
                "open_items": list(self.open_comments),
            },
            "stats": {
                "chapter_count": self.chapter_count,
                "table_count": self.table_count,
                "media_count": self.media_count,
                "total_chars": self.total_chars,
            },
            "artifacts": list(self.artifacts),
            "git": {
                "branch": self.git_branch,
                "commit": self.git_commit,
                "repo_url": self.repo_url,
            },
        }


def _extract_project_title(project_root: Path, fallback: str) -> str:
    project_json = project_root / "data" / "project.json"
    if project_json.is_file():
        try:
            raw = json.loads(project_json.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for key in ("project_name", "name", "title"):
                    val = raw.get(key)
                    if isinstance(val, str) and val.strip():
                        return val.strip()
                meta = raw.get("project")
                if isinstance(meta, dict):
                    for key in ("name", "title", "project_name"):
                        val = meta.get(key)
                        if isinstance(val, str) and val.strip():
                            return val.strip()
        except Exception:
            pass
    return fallback


def _discover_artifacts(project_root: Path) -> list[dict[str, Any]]:
    dist_dir = project_root / "dist"
    if not dist_dir.is_dir():
        return []
    order = {".docx": 0, ".pdf": 1, ".xlsx": 2, ".zip": 3, ".md": 4, ".html": 5}
    found: list[dict[str, Any]] = []
    for item in sorted(
        dist_dir.iterdir(),
        key=lambda p: (order.get(p.suffix.lower(), 99), p.name),
    ):
        if item.is_file() and not item.name.startswith("."):
            found.append(
                {
                    "name": item.name,
                    "rel_path": item.relative_to(project_root).as_posix(),
                    "ext": item.suffix.lower().lstrip("."),
                    "size_bytes": item.stat().st_size,
                }
            )
    return found


def build_review_summary(
    project_root: str | Path,
    *,
    draft_id: str | None = None,
    repo_url: str | None = None,
) -> ReviewNotificationSummary:
    root = Path(project_root).resolve()
    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
        packet = prepare_review_packet(root, draft_id=draft_id)

    project_title = _extract_project_title(root, packet["project_name"])
    # Resolve draft display title from atomdocs.yaml if possible
    draft_title = packet["draft_id"]
    try:
        from atomdocs.project import load_project

        loaded = load_project(root)
        spec = loaded.manifest.content.drafts.get(packet["draft_id"])
        if spec and getattr(spec, "title", None):
            draft_title = str(spec.title)
    except Exception:
        pass

    validation = packet.get("deterministic_validation") or {}
    review = packet.get("current_review_status") or {}
    reviewer_obj = review.get("reviewer") or {}
    reviewer_label = ""
    if isinstance(reviewer_obj, dict) and reviewer_obj:
        role = str(reviewer_obj.get("role") or "").strip()
        agent = str(reviewer_obj.get("agent") or "").strip()
        reviewer_label = f"{role} ({agent})" if role and agent else (role or agent)

    all_decisions = load_decisions(root)
    pending_decisions = [
        {
            "code": str(d.get("code") or ""),
            "title": str(d.get("title") or ""),
            "severity": str(d.get("severity") or "warning"),
            "impact": str(d.get("impact") or ""),
            "recommendation": str(d.get("recommendation") or ""),
        }
        for d in all_decisions
        if str(d.get("status") or "").lower() != "resolved"
    ]

    all_comments = load_review_comments(root)
    open_comments = [
        c.model_dump(mode="json") for c in all_comments if c.status == "open"
    ]

    git_meta = detect_git_metadata(root)
    resolved_repo_url = (repo_url or "").strip() or git_meta["repo_url"]
    stats = packet.get("stats") or {}
    artifacts = _discover_artifacts(root)

    return ReviewNotificationSummary(
        project_root=root,
        project_name=packet["project_name"],
        project_title=project_title,
        draft_id=packet["draft_id"],
        draft_title=draft_title,
        content_fingerprint=packet["content_fingerprint"],
        validation_passed=bool(validation.get("passed", False)),
        policy_total=int(validation.get("policy_total", 0) or 0),
        policy_failed=int(validation.get("policy_failed", 0) or 0),
        review_status=str(review.get("status") or "missing"),
        review_passed=bool(review.get("passed", False)),
        review_message=str(review.get("message") or ""),
        reviewer_label=reviewer_label,
        open_blocking=tuple(review.get("open_blocking") or ()),
        open_major=tuple(review.get("open_major") or ()),
        decisions_total=len(all_decisions),
        decisions_pending=len(pending_decisions),
        pending_decisions=tuple(pending_decisions),
        human_comments_total=len(all_comments),
        human_comments_open=len(open_comments),
        open_comments=tuple(open_comments),
        chapter_count=int(stats.get("chapter_count", 0) or 0),
        table_count=int(stats.get("table_count", 0) or 0),
        media_count=int(stats.get("media_count", 0) or 0),
        total_chars=int(stats.get("total_chars", 0) or 0),
        artifacts=tuple(artifacts),
        git_branch=git_meta["branch"],
        git_commit=git_meta["commit"],
        repo_url=resolved_repo_url,
    )


class ChannelAdapter(Protocol):
    channel: str

    def build_payload(
        self,
        summary: ReviewNotificationSummary,
        *,
        review_url: str | None = None,
        event: NotifyEvent = "build",
        note: str | None = None,
        secret: str | None = None,
    ) -> dict[str, Any]: ...

    def send(
        self,
        webhook_url: str,
        payload: dict[str, Any],
        *,
        timeout: float = 15.0,
    ) -> dict[str, Any]: ...


_REVIEW_STATUS_ZH = {
    "approved": "已批准定稿",
    "approved_with_notes": "附注放行",
    "changes_requested": "退回修改",
    "stale": "签收已过期",
    "missing": "待审校",
    "invalid": "签收异常",
}

_EVENT_TITLES = {
    "build": "AtomDocs 审阅通知",
    "review_updated": "AtomDocs 批注与裁决更新",
    "approved": "AtomDocs 定稿签认通过",
    "changes_requested": "AtomDocs 审校退回修改",
}

_SEVERITY_TAG = {
    "blocking": "阻断",
    "major": "重要",
    "minor": "一般",
    "suggestion": "建议",
}


def compute_feishu_sign(secret: str, timestamp: int | str) -> str:
    """Compute Feishu custom bot HMAC-SHA256 signature."""
    string_to_sign = f"{timestamp}\n{secret}".encode("utf-8")
    digest = hmac.new(string_to_sign, digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


class FeishuAdapter:
    """Feishu / Lark custom bot adapter emitting Interactive Card JSON 2.0."""

    channel = "feishu"

    def _select_theme(
        self,
        summary: ReviewNotificationSummary,
        event: NotifyEvent,
    ) -> tuple[str, str, str]:
        """Return (header_template, badge_text, badge_color)."""
        if event == "changes_requested" or summary.review_status == "changes_requested":
            return "red", "退回修改", "red"
        if not summary.validation_passed:
            return "red", "门禁阻断", "red"
        if event == "approved" or (
            summary.review_passed
            and summary.decisions_pending == 0
            and summary.human_comments_open == 0
        ):
            return "green", "可放行交付", "green"
        if summary.decisions_pending > 0 or summary.human_comments_open > 0:
            return "orange", f"待处置 {summary.decisions_pending + summary.human_comments_open} 项", "orange"
        if summary.review_status == "approved_with_notes":
            return "wathet", "附注放行", "blue"
        return "blue", "待审阅", "blue"

    def build_payload(
        self,
        summary: ReviewNotificationSummary,
        *,
        review_url: str | None = None,
        event: NotifyEvent = "build",
        note: str | None = None,
        secret: str | None = None,
    ) -> dict[str, Any]:
        template, badge_text, badge_color = self._select_theme(summary, event)
        short_fp = summary.content_fingerprint.removeprefix("sha256:")[:12]
        event_prefix = _EVENT_TITLES.get(event, "AtomDocs 审阅通知")

        gate_label = (
            f"通过 ({summary.policy_total} 项)"
            if summary.validation_passed and summary.policy_total
            else ("通过" if summary.validation_passed else f"失败 ({summary.policy_failed} 项)")
        )
        review_label = _REVIEW_STATUS_ZH.get(summary.review_status, summary.review_status)
        conflict_label = (
            f"{summary.decisions_pending} / {summary.decisions_total} 待决"
            if summary.decisions_total
            else "0 项"
        )
        comment_label = (
            f"{summary.human_comments_open} 条未闭环"
            if summary.human_comments_open
            else f"{summary.human_comments_total} 条已清零"
        )

        elements: list[dict[str, Any]] = [
            {
                "tag": "column_set",
                "flex_mode": "bisect",
                "background_style": "grey",
                "horizontal_spacing": "8px",
                "columns": [
                    self._metric_column("校验门禁", gate_label, "green" if summary.validation_passed else "red"),
                    self._metric_column("审校状态", review_label, "green" if summary.review_passed else "orange"),
                    self._metric_column("冲突台账", conflict_label, "orange" if summary.decisions_pending else "green"),
                    self._metric_column("人工批注", comment_label, "red" if summary.human_comments_open else "green"),
                ],
            },
        ]

        # Metadata overview
        meta_parts = [
            f"**草稿**：{summary.draft_title}（`{summary.draft_id}`）",
            f"**规模**：{summary.chapter_count} 章 · {summary.total_chars:,} 字 · {summary.table_count} 表 · {summary.media_count} 图",
        ]
        if summary.git_branch or summary.git_commit:
            git_str = f"{summary.git_branch}@{summary.git_commit}".strip("@")
            meta_parts.append(f"**版本**：`{git_str}`")
        if summary.reviewer_label:
            meta_parts.append(f"**当前签收**：{summary.reviewer_label}")

        elements.append(
            {
                "tag": "markdown",
                "content": "\n".join(meta_parts),
            }
        )

        if note and note.strip():
            elements.append({"tag": "hr"})
            elements.append(
                {
                    "tag": "markdown",
                    "content": f"**本次动态**\n{note.strip()}",
                }
            )

        # Pending conflicts highlight
        if summary.pending_decisions:
            lines = ["**待裁决跨文档冲突（Top 5）**"]
            for item in summary.pending_decisions[:5]:
                code = item["code"]
                title = item["title"]
                lines.append(f"- `{code}` {title}")
            if len(summary.pending_decisions) > 5:
                lines.append(f"- *另有 {len(summary.pending_decisions) - 5} 项，请在审阅页查看*")
            elements.append({"tag": "hr"})
            elements.append({"tag": "markdown", "content": "\n".join(lines)})

        # Open human annotations highlight
        if summary.open_comments:
            lines = ["**待处理人工批注（Top 5）**"]
            for item in summary.open_comments[:5]:
                sev = _SEVERITY_TAG.get(str(item.get("severity")), str(item.get("severity")))
                cid = item.get("id", "")
                loc = item.get("location", "")
                author = item.get("author", "")
                text = str(item.get("comment", ""))
                if len(text) > 80:
                    text = text[:77] + "..."
                lines.append(f"- **[{sev}] `{cid}`** {loc}（{author}）：{text}")
            if len(summary.open_comments) > 5:
                lines.append(f"- *另有 {len(summary.open_comments) - 5} 条批注，请在审阅页查看*")
            elements.append({"tag": "hr"})
            elements.append({"tag": "markdown", "content": "\n".join(lines)})

        # Action buttons
        action_columns: list[dict[str, Any]] = []
        clean_review_url = (review_url or "").strip().rstrip("/")
        if clean_review_url:
            action_columns.append(
                self._button_column("进入在线审阅与批注", clean_review_url, btn_type="primary")
            )
            docx_artifact = next((a for a in summary.artifacts if a["ext"] == "docx"), None)
            if docx_artifact:
                action_columns.append(
                    self._button_column(
                        "下载正式 DOCX",
                        f"{clean_review_url}/artifacts/{docx_artifact['name']}",
                        btn_type="default",
                    )
                )
        if summary.repo_url:
            action_columns.append(
                self._button_column("查看 Git 仓库", summary.repo_url, btn_type="default")
            )

        if action_columns:
            elements.append({"tag": "hr"})
            elements.append(
                {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "horizontal_spacing": "8px",
                    "columns": action_columns,
                }
            )

        # Footer
        elements.append(
            {
                "tag": "markdown",
                "content": f"<font color='grey'>AtomDocs 确定性文档工程 · 内容指纹 `{short_fp}` · {time.strftime('%Y-%m-%d %H:%M')}</font>",
            }
        )

        card = {
            "schema": "2.0",
            "config": {
                "wide_screen_mode": True,
                "update_multi": True,
            },
            "header": {
                "template": template,
                "title": {
                    "tag": "plain_text",
                    "content": f"{event_prefix} · {summary.project_title}",
                },
                "subtitle": {
                    "tag": "plain_text",
                    "content": f"{summary.draft_title} · 指纹 {short_fp}",
                },
                "text_tag_list": [
                    {
                        "tag": "text_tag",
                        "text": {"tag": "plain_text", "content": badge_text},
                        "color": badge_color,
                    }
                ],
            },
            "body": {
                "elements": elements,
            },
        }

        envelope: dict[str, Any] = {
            "msg_type": "interactive",
            "card": card,
        }
        if secret and secret.strip():
            ts = str(int(time.time()))
            envelope["timestamp"] = ts
            envelope["sign"] = compute_feishu_sign(secret.strip(), ts)
        return envelope

    @staticmethod
    def _metric_column(label: str, value: str, color: str) -> dict[str, Any]:
        return {
            "tag": "column",
            "width": "weighted",
            "weight": 1,
            "vertical_align": "top",
            "elements": [
                {
                    "tag": "markdown",
                    "content": f"<font color='grey'>{label}</font>\n**<font color='{color}'>{value}</font>**",
                }
            ],
        }

    @staticmethod
    def _button_column(label: str, url: str, *, btn_type: str = "default") -> dict[str, Any]:
        return {
            "tag": "column",
            "width": "auto",
            "elements": [
                {
                    "tag": "button",
                    "text": {"tag": "plain_text", "content": label},
                    "type": btn_type,
                    "size": "medium",
                    "behaviors": [
                        {
                            "type": "open_url",
                            "default_url": url,
                        }
                    ],
                }
            ],
        }

    def send(
        self,
        webhook_url: str,
        payload: dict[str, Any],
        *,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = Request(
            webhook_url,
            data=raw,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urlopen(req, timeout=timeout) as resp:
                status_code = resp.status
                body_text = resp.read().decode("utf-8", errors="replace")
        except HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"Feishu webhook HTTP {exc.code}: {err_body or exc.reason}"
            ) from exc
        except URLError as exc:
            raise RuntimeError(f"Feishu webhook connection failed: {exc.reason}") from exc

        try:
            parsed = json.loads(body_text) if body_text else {}
        except json.JSONDecodeError:
            parsed = {"raw": body_text}

        # Feishu returns {"code": 0, "msg": "success"} or {"StatusCode": 0, "StatusMessage": "success"}
        code = parsed.get("code", parsed.get("StatusCode", 0))
        if isinstance(code, int) and code != 0:
            msg = parsed.get("msg", parsed.get("StatusMessage", body_text))
            raise RuntimeError(f"Feishu webhook rejected card (code={code}): {msg}")

        return {
            "http_status": status_code,
            "response": parsed,
        }


_ADAPTERS: dict[str, ChannelAdapter] = {
    "feishu": FeishuAdapter(),
}


def get_adapter(channel: str) -> ChannelAdapter:
    key = channel.strip().lower()
    if key not in _ADAPTERS:
        raise ValueError(
            f"Unsupported notification channel {channel!r}; supported: {', '.join(_ADAPTERS)}"
        )
    return _ADAPTERS[key]


def resolve_feishu_webhook(explicit: str | None = None) -> str:
    return (
        (explicit or "").strip()
        or os.environ.get("ATOMDOCS_FEISHU_WEBHOOK", "").strip()
        or os.environ.get("FEISHU_WEBHOOK_URL", "").strip()
    )


def resolve_feishu_secret(explicit: str | None = None) -> str:
    return (
        (explicit or "").strip()
        or os.environ.get("ATOMDOCS_FEISHU_SECRET", "").strip()
        or os.environ.get("FEISHU_WEBHOOK_SECRET", "").strip()
    )


def send_notification(
    project_root: str | Path,
    *,
    channel: str = "feishu",
    webhook_url: str | None = None,
    secret: str | None = None,
    review_url: str | None = None,
    repo_url: str | None = None,
    draft_id: str | None = None,
    event: NotifyEvent = "build",
    note: str | None = None,
    dry_run: bool = False,
    output_json: Path | None = None,
) -> dict[str, Any]:
    adapter = get_adapter(channel)
    summary = build_review_summary(
        project_root,
        draft_id=draft_id,
        repo_url=repo_url,
    )
    resolved_webhook = resolve_feishu_webhook(webhook_url) if channel == "feishu" else (webhook_url or "").strip()
    resolved_secret = resolve_feishu_secret(secret) if channel == "feishu" else (secret or "").strip()

    payload = adapter.build_payload(
        summary,
        review_url=review_url,
        event=event,
        note=note,
        secret=resolved_secret or None,
    )

    if output_json is not None:
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    delivery: dict[str, Any]
    if dry_run:
        delivery = {"delivered": False, "dry_run": True}
    else:
        if not resolved_webhook:
            raise ValueError(
                "Missing Feishu webhook URL. Pass --webhook, set ATOMDOCS_FEISHU_WEBHOOK, or use --dry-run."
            )
        resp = adapter.send(resolved_webhook, payload)
        delivery = {"delivered": True, "dry_run": False, **resp}

    return {
        "channel": channel,
        "event": event,
        "summary": summary.as_dict(),
        "payload": payload,
        "delivery": delivery,
        "output_json": str(output_json) if output_json else None,
    }
