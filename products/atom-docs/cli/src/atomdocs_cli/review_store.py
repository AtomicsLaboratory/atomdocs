"""Git-native persistence for human review annotations and conflict decisions."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit
import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator


REVIEW_COMMENTS_REL_PATH = Path("data/review-comments.json")
DECISIONS_REL_PATH = Path("data/decisions.json")

CommentDimension = Literal[
    "grounding",
    "numerical",
    "style",
    "completeness",
    "compliance",
]
CommentSeverity = Literal["blocking", "major", "minor", "suggestion"]
CommentStatus = Literal["open", "resolved"]


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class HumanReviewComment(BaseModel):
    """One human inline/block annotation persisted in Git under data/review-comments.json."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(default_factory=lambda: f"CMT-{uuid.uuid4().hex[:6].upper()}")
    block_id: str = ""
    location: str
    quote: str = ""
    comment: str
    recommendation: str = ""
    dimension: CommentDimension = "grounding"
    severity: CommentSeverity = "major"
    author: str = "审校专家"
    role: str = "人工审校"
    status: CommentStatus = "open"
    content_fingerprint: str = ""
    created_at: str = Field(default_factory=_utc_now)
    resolved_at: str | None = None

    @field_validator("location", "comment", "author")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("location, comment, and author must not be empty")
        return cleaned


def review_comments_path(project_root: str | Path) -> Path:
    return Path(project_root).resolve() / REVIEW_COMMENTS_REL_PATH


def load_review_comments(project_root: str | Path) -> list[HumanReviewComment]:
    path = review_comments_path(project_root)
    if not path.is_file():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    items = raw.get("comments", raw) if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    return [HumanReviewComment.model_validate(item) for item in items]


def save_review_comments(
    project_root: str | Path,
    comments: list[HumanReviewComment],
) -> Path:
    path = review_comments_path(project_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "1",
        "updated_at": _utc_now(),
        "comments": [c.model_dump(mode="json") for c in comments],
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return path


def add_review_comment(
    project_root: str | Path,
    data: dict[str, Any],
) -> tuple[HumanReviewComment, Path]:
    existing = load_review_comments(project_root)
    next_num = len(existing) + 1
    existing_ids = {c.id for c in existing}
    while f"CMT-{next_num:03d}" in existing_ids:
        next_num += 1
    payload = dict(data)
    if not str(payload.get("id") or "").strip():
        payload["id"] = f"CMT-{next_num:03d}"
    comment = HumanReviewComment.model_validate(payload)
    existing.append(comment)
    path = save_review_comments(project_root, existing)
    return comment, path


def update_review_comment(
    project_root: str | Path,
    comment_id: str,
    updates: dict[str, Any],
) -> tuple[HumanReviewComment, Path]:
    existing = load_review_comments(project_root)
    for idx, item in enumerate(existing):
        if item.id == comment_id:
            merged = item.model_dump(mode="json")
            for key in ("comment", "recommendation", "dimension", "severity", "status", "location", "quote"):
                if key in updates and updates[key] is not None:
                    merged[key] = updates[key]
            if merged.get("status") == "resolved" and not merged.get("resolved_at"):
                merged["resolved_at"] = _utc_now()
            elif merged.get("status") == "open":
                merged["resolved_at"] = None
            updated = HumanReviewComment.model_validate(merged)
            existing[idx] = updated
            path = save_review_comments(project_root, existing)
            return updated, path
    raise KeyError(f"Review comment not found: {comment_id}")


def delete_review_comment(
    project_root: str | Path,
    comment_id: str,
) -> Path:
    existing = load_review_comments(project_root)
    remaining = [c for c in existing if c.id != comment_id]
    if len(remaining) == len(existing):
        raise KeyError(f"Review comment not found: {comment_id}")
    return save_review_comments(project_root, remaining)


def load_decisions(project_root: str | Path) -> list[dict[str, Any]]:
    path = Path(project_root).resolve() / DECISIONS_REL_PATH
    if not path.is_file():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    items = raw.get("decisions", raw) if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return []
    return [dict(item) for item in items if isinstance(item, dict)]


def resolve_decision(
    project_root: str | Path,
    code: str,
    *,
    status: Literal["resolved", "pending"] = "resolved",
    resolution_note: str,
    decided_by: str,
) -> tuple[dict[str, Any], Path]:
    path = Path(project_root).resolve() / DECISIONS_REL_PATH
    if not path.is_file():
        raise FileNotFoundError(f"Decisions file not found: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    is_wrapped = isinstance(raw, dict) and isinstance(raw.get("decisions"), list)
    items = raw["decisions"] if is_wrapped else raw
    if not isinstance(items, list):
        raise ValueError("Invalid data/decisions.json format")

    note_clean = resolution_note.strip()
    decider_clean = decided_by.strip()
    if status == "resolved" and not note_clean:
        raise ValueError("resolution_note is required when resolving a decision")
    if status == "resolved" and not decider_clean:
        raise ValueError("decided_by is required when resolving a decision")

    updated_item: dict[str, Any] | None = None
    for item in items:
        if isinstance(item, dict) and str(item.get("code")) == code:
            item["status"] = status
            item["resolution_note"] = note_clean
            item["decided_by"] = decider_clean
            updated_item = dict(item)
            break

    if updated_item is None:
        raise KeyError(f"Decision code not found: {code}")

    path.write_text(
        json.dumps(raw, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return updated_item, path


def sanitize_repo_url(raw_url: str) -> str:
    """Strip embedded credentials and trailing .git from a Git remote URL."""
    url = raw_url.strip()
    if not url:
        return ""
    if url.startswith(("http://", "https://")):
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        path = re.sub(r"\.git$", "", parts.path)
        return urlunsplit((parts.scheme, host, path, "", ""))
    # Convert scp-style git@host:org/repo.git -> https://host/org/repo
    ssh_match = re.match(r"^[^@]+@([^:]+):(.+?)(?:\.git)?$", url)
    if ssh_match:
        return f"https://{ssh_match.group(1)}/{ssh_match.group(2)}"
    return ""


def detect_git_metadata(project_root: str | Path) -> dict[str, str]:
    root = Path(project_root).resolve()
    result = {"branch": "", "commit": "", "repo_url": ""}
    if not (root / ".git").exists():
        return result

    def _run(*args: str) -> str:
        try:
            proc = subprocess.run(
                ["git", "-C", str(root), *args],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            return proc.stdout.strip() if proc.returncode == 0 else ""
        except Exception:
            return ""

    result["branch"] = _run("rev-parse", "--abbrev-ref", "HEAD")
    result["commit"] = _run("rev-parse", "--short", "HEAD")
    remote = _run("remote", "get-url", "origin")
    result["repo_url"] = sanitize_repo_url(remote)
    return result


def git_auto_commit(
    project_root: str | Path,
    rel_paths: list[str],
    message: str,
) -> dict[str, Any]:
    """Commit only specified review files if inside a Git repo with changes."""
    root = Path(project_root).resolve()
    if not (root / ".git").exists():
        return {"committed": False, "reason": "not a git repository"}
    existing_paths = [p for p in rel_paths if (root / p).exists()]
    if not existing_paths:
        return {"committed": False, "reason": "no review files to commit"}
    try:
        subprocess.run(
            ["git", "-C", str(root), "add", "--", *existing_paths],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        diff = subprocess.run(
            ["git", "-C", str(root), "diff", "--cached", "--quiet", "--", *existing_paths],
            capture_output=True,
            timeout=5,
            check=False,
        )
        if diff.returncode == 0:
            return {"committed": False, "reason": "no staged changes"}
        subprocess.run(
            ["git", "-C", str(root), "commit", "-m", message, "--", *existing_paths],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        )
        sha = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        ).stdout.strip()
        return {"committed": True, "commit": sha, "files": existing_paths}
    except Exception as exc:
        return {"committed": False, "reason": str(exc)}
