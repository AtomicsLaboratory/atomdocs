"""Fingerprint-bound independent Agent Review protocol for AtomDocs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from atomdocs.build_models import BuildSelection
from atomdocs.build_pipeline import validate
from atomdocs.errors import PresentationError
from atomdocs.fingerprints import fingerprint_bytes
from atomdocs.project import load_project


REVIEW_VERDICT_REL_PATH = Path("data/review-verdict.json")

ReviewDimension = Literal[
    "grounding",
    "numerical",
    "style",
    "completeness",
    "compliance",
]
ReviewSeverity = Literal["blocking", "major", "minor", "suggestion"]
ReviewFindingStatus = Literal["open", "resolved", "wontfix"]
ReviewDecision = Literal["approved", "approved_with_notes", "changes_requested"]


class ReviewerIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent: str
    role: str = "独立审校总工"
    model: str = ""
    isolated_context: bool = True

    @field_validator("agent", "role")
    @classmethod
    def non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("reviewer agent and role must not be empty")
        return value.strip()


class ReviewFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    dimension: ReviewDimension
    severity: ReviewSeverity
    location: str
    quote: str = ""
    issue: str
    recommendation: str
    status: ReviewFindingStatus = "open"

    @field_validator("id", "location", "issue", "recommendation")
    @classmethod
    def non_empty_fields(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("review finding required fields must not be empty")
        return value.strip()


class DimensionScore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    score: int = Field(ge=1, le=5)
    verdict: Literal["pass", "warn", "fail"]
    notes: str = ""


class ReviewVerdict(BaseModel):
    """Structured, content-fingerprint-bound signoff written by an independent Reviewer Agent."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1"
    draft_id: str
    content_fingerprint: str
    reviewer: ReviewerIdentity
    verdict: ReviewDecision
    dimensions: dict[ReviewDimension, DimensionScore] = Field(default_factory=dict)
    findings: tuple[ReviewFinding, ...] = ()
    summary: str
    reviewed_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    )

    @field_validator("draft_id", "content_fingerprint", "summary")
    @classmethod
    def non_empty_core(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("review verdict core fields must not be empty")
        return value.strip()

    @model_validator(mode="after")
    def blocking_findings_prevent_approval(self) -> "ReviewVerdict":
        if self.schema_version != "1":
            raise ValueError(f"unsupported review verdict schema: {self.schema_version}")
        if not self.content_fingerprint.startswith("sha256:"):
            raise ValueError("content_fingerprint must start with 'sha256:'")
        open_blocking = [
            f.id for f in self.findings if f.severity == "blocking" and f.status == "open"
        ]
        if self.verdict in {"approved", "approved_with_notes"} and open_blocking:
            raise ValueError(
                "cannot approve review while blocking findings remain open: "
                f"{open_blocking}"
            )
        return self


@dataclass(frozen=True, slots=True)
class ReviewVerification:
    status: Literal["approved", "approved_with_notes", "changes_requested", "stale", "missing", "invalid"]
    passed: bool
    verdict_path: Path
    current_fingerprint: str
    reviewed_fingerprint: str | None
    draft_id: str
    reviewer: dict[str, Any] | None
    open_blocking: tuple[str, ...]
    open_major: tuple[str, ...]
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "passed": self.passed,
            "verdict_path": str(self.verdict_path),
            "current_fingerprint": self.current_fingerprint,
            "reviewed_fingerprint": self.reviewed_fingerprint,
            "draft_id": self.draft_id,
            "reviewer": self.reviewer,
            "open_blocking": list(self.open_blocking),
            "open_major": list(self.open_major),
            "message": self.message,
        }


def review_verdict_path(project_root: str | Path) -> Path:
    return Path(project_root).resolve() / REVIEW_VERDICT_REL_PATH


def prepare_review_packet(
    root: str | Path = ".",
    *,
    draft_id: str | None = None,
) -> dict[str, Any]:
    """Assemble an isolated, self-contained review packet for an independent Reviewer Agent."""

    project = load_project(root)
    project_root = project.root
    target_draft = draft_id or project.manifest.content.resolved_entry_draft()
    selection = BuildSelection(draft_id=target_draft)

    # Compile and run deterministic gates (do not fail packet assembly on review gate itself;
    # try validate first and fall back to compiling content if needed).
    validation_summary: dict[str, Any]
    try:
        build_res = validate(project_root, selection=selection)
        content = build_res.content
        validation_summary = {
            "passed": build_res.quality.passed,
            "policy_total": len(build_res.policy.diagnostics),
            "policy_failed": sum(1 for d in build_res.policy.diagnostics if not d.passed),
            "policy_warnings": [
                {"id": d.assertion_id, "title": d.rule_title, "message": d.message}
                for d in build_res.policy.diagnostics
                if not d.passed and d.disposition == "report"
            ],
        }
    except Exception as exc:
        # Even if a blocking gate failed (such as missing review signoff), expose compiled content
        from atomdocs.build_pipeline import _compile_draft_only

        content = _compile_draft_only(project, target_draft)
        validation_summary = {
            "passed": False,
            "error": str(exc),
        }

    blocks = content.blocks
    outline = [
        {"id": item.block_id, "depth": item.depth, "title": item.title}
        for item in content.outline()
    ]
    chapter_stats: list[dict[str, Any]] = []
    current_ch: dict[str, Any] | None = None
    for blk in blocks:
        if blk.kind == "heading" and blk.depth == 1:
            current_ch = {"id": blk.id, "title": blk.text.strip(), "chars": 0, "tables": 0, "media": 0}
            chapter_stats.append(current_ch)
        elif current_ch is not None:
            if blk.kind in {"paragraph", "heading", "code"}:
                current_ch["chars"] += len(blk.text)
            elif blk.kind in {"ordered_list", "unordered_list"}:
                current_ch["chars"] += sum(len(x) for x in blk.items)
            elif blk.kind == "table":
                current_ch["tables"] += 1
                current_ch["chars"] += sum(len(c) for row in blk.rows for c in row)
            elif blk.kind == "media":
                current_ch["media"] += 1

    inputs_dir = project_root / "inputs"
    input_files = (
        sorted(
            p.relative_to(project_root).as_posix()
            for p in inputs_dir.rglob("*")
            if p.is_file() and not p.name.startswith(".")
        )
        if inputs_dir.is_dir()
        else []
    )
    decisions_path = project_root / "data" / "decisions.json"
    decisions_summary: list[dict[str, Any]] = []
    if decisions_path.is_file():
        try:
            raw_dec = json.loads(decisions_path.read_text(encoding="utf-8"))
            items = raw_dec.get("decisions", raw_dec) if isinstance(raw_dec, dict) else raw_dec
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, dict):
                        decisions_summary.append(
                            {
                                "code": item.get("code"),
                                "title": item.get("title"),
                                "severity": item.get("severity"),
                                "status": item.get("status"),
                            }
                        )
        except Exception:
            pass

    existing_review = verify_review_verdict(
        project_root,
        content.fingerprint,
        draft_id=target_draft,
    )

    draft_source = str(project.manifest.content.drafts[target_draft].source)
    return {
        "schema_version": "1",
        "project": str(project_root),
        "project_name": project_root.name,
        "domain": project.plugin.id,
        "draft_id": target_draft,
        "draft_source": draft_source,
        "content_fingerprint": content.fingerprint,
        "stats": {
            "block_count": len(blocks),
            "table_count": sum(1 for b in blocks if b.kind == "table"),
            "media_count": sum(1 for b in blocks if b.kind == "media"),
            "chapter_count": len(chapter_stats),
            "total_chars": sum(c["chars"] for c in chapter_stats),
        },
        "chapters": chapter_stats,
        "outline": outline[:80],
        "input_files": input_files,
        "decisions": decisions_summary,
        "deterministic_validation": validation_summary,
        "current_review_status": existing_review.as_dict(),
        "review_rubric": {
            "instructions": (
                "以独立审校总工（隔离撰写上下文）身份逐项审查正式报批稿："
                "1) grounding 事实溯源：核心数据与结论是否严格忠于 inputs/ 原件，有无虚构；"
                "2) numerical 投资与数值：人天、单价、总投资、计税口径前后文是否严格一致；"
                "3) style 公文语言与口径：是否符合设计院正式公文规范，无 AI 套话、无内部黑话、无标点病句；"
                "4) completeness 章节深度与图表：11 章是否齐全，功能/接口/安全方案是否详写展开，图表是否清晰匹配；"
                "5) compliance 合规与风险：未决冲突是否诚实披露于内部核查单且未污染正式稿。"
            ),
            "output_target": str(REVIEW_VERDICT_REL_PATH),
            "required_content_fingerprint": content.fingerprint,
        },
    }


def record_review_verdict(
    root: str | Path,
    payload: dict[str, Any] | ReviewVerdict,
    *,
    require_current_fingerprint: bool = True,
) -> tuple[ReviewVerdict, Path, str]:
    """Validate and persist a fingerprint-bound Agent Review verdict to data/review-verdict.json."""

    project = load_project(root)
    project_root = project.root
    verdict = (
        payload
        if isinstance(payload, ReviewVerdict)
        else ReviewVerdict.model_validate(payload)
    )
    if verdict.draft_id not in project.manifest.content.drafts:
        raise PresentationError(
            f"[QG-REVIEW-DRAFT] unknown draft {verdict.draft_id!r}"
        )

    if require_current_fingerprint:
        from atomdocs.build_pipeline import _compile_draft_only

        compiled = _compile_draft_only(project, verdict.draft_id)
        if verdict.content_fingerprint != compiled.fingerprint:
            raise PresentationError(
                "[QG-REVIEW-STALE] review verdict content_fingerprint "
                f"{verdict.content_fingerprint} does not match current compiled "
                f"draft fingerprint {compiled.fingerprint}"
            )

    target = review_verdict_path(project_root)
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(
        verdict.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8") + b"\n"
    target.write_bytes(raw)
    return verdict, target, fingerprint_bytes(raw)


def verify_review_verdict(
    project_root: str | Path,
    current_fingerprint: str,
    *,
    draft_id: str,
) -> ReviewVerification:
    """Verify whether data/review-verdict.json contains a valid, non-stale approval."""

    path = review_verdict_path(project_root)
    if not path.is_file():
        return ReviewVerification(
            status="missing",
            passed=False,
            verdict_path=path,
            current_fingerprint=current_fingerprint,
            reviewed_fingerprint=None,
            draft_id=draft_id,
            reviewer=None,
            open_blocking=(),
            open_major=(),
            message=f"未找到独立 Agent Review 审校签收文件：{REVIEW_VERDICT_REL_PATH}",
        )
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        verdict = ReviewVerdict.model_validate(raw)
    except Exception as exc:
        return ReviewVerification(
            status="invalid",
            passed=False,
            verdict_path=path,
            current_fingerprint=current_fingerprint,
            reviewed_fingerprint=None,
            draft_id=draft_id,
            reviewer=None,
            open_blocking=(),
            open_major=(),
            message=f"审校签收文件格式无效：{exc}",
        )

    open_blocking = tuple(
        f.id for f in verdict.findings if f.severity == "blocking" and f.status == "open"
    )
    open_major = tuple(
        f.id for f in verdict.findings if f.severity == "major" and f.status == "open"
    )
    reviewer_info = verdict.reviewer.model_dump(mode="json")

    if verdict.draft_id != draft_id or verdict.content_fingerprint != current_fingerprint:
        return ReviewVerification(
            status="stale",
            passed=False,
            verdict_path=path,
            current_fingerprint=current_fingerprint,
            reviewed_fingerprint=verdict.content_fingerprint,
            draft_id=draft_id,
            reviewer=reviewer_info,
            open_blocking=open_blocking,
            open_major=open_major,
            message=(
                f"审校签收已过期：已审指纹 {verdict.content_fingerprint[:19]}... "
                f"与当前正文指纹 {current_fingerprint[:19]}... 不一致，请重新执行独立 Agent Review"
            ),
        )

    if verdict.verdict == "changes_requested" or open_blocking:
        return ReviewVerification(
            status="changes_requested",
            passed=False,
            verdict_path=path,
            current_fingerprint=current_fingerprint,
            reviewed_fingerprint=verdict.content_fingerprint,
            draft_id=draft_id,
            reviewer=reviewer_info,
            open_blocking=open_blocking,
            open_major=open_major,
            message=f"独立审校退修中（verdict={verdict.verdict}，未关闭阻断项={list(open_blocking)}）",
        )

    return ReviewVerification(
        status=verdict.verdict,
        passed=True,
        verdict_path=path,
        current_fingerprint=current_fingerprint,
        reviewed_fingerprint=verdict.content_fingerprint,
        draft_id=draft_id,
        reviewer=reviewer_info,
        open_blocking=open_blocking,
        open_major=open_major,
        message=(
            f"独立审校已通过（{verdict.reviewer.role} / {verdict.reviewer.agent}，"
            f"verdict={verdict.verdict}，指纹已锁定）"
        ),
    )
