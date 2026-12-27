"""Production delivery bundle packager for AtomDocs projects."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from typing import Any, Literal
import zipfile

from atomdocs.build_models import BuildResult, BuildSelection
from atomdocs.build_pipeline import build
from atomdocs.contracts_project import BundleAttachmentSpec, BundleSpec
from atomdocs.errors import PresentationError
from atomdocs.fingerprints import fingerprint_bytes
from atomdocs.project import load_project
from atomdocs.review import verify_review_verdict


_FORMAT_CATEGORY: dict[str, str] = {
    "docx": "01-正式报告",
    "pdf": "01-正式报告",
    "markdown": "01-正式报告",
    "html": "01-正式报告",
    "xlsx": "02-配套附表",
    "pptx": "02-配套附表",
}


@dataclass(frozen=True, slots=True)
class BundleEntry:
    archive_path: str
    category: str
    source_kind: str  # artifact | extra_artifact | attachment | evidence | manifest
    size_bytes: int
    fingerprint: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.archive_path,
            "category": self.category,
            "source_kind": self.source_kind,
            "size_bytes": self.size_bytes,
            "fingerprint": self.fingerprint,
        }


@dataclass(frozen=True, slots=True)
class BundleResult:
    bundle_id: str
    bundle_name: str
    output_path: Path
    format: Literal["zip", "dir"]
    fingerprint: str
    entries: tuple[BundleEntry, ...]
    primary_build: BuildResult
    extra_builds: tuple[BuildResult, ...]
    manifest: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "bundle_id": self.bundle_id,
            "bundle_name": self.bundle_name,
            "output_path": str(self.output_path),
            "format": self.format,
            "fingerprint": self.fingerprint,
            "entry_count": len(self.entries),
            "entries": [item.as_dict() for item in self.entries],
            "quality_passed": self.primary_build.quality.passed,
            "policy_total": len(self.primary_build.policy.diagnostics),
            "policy_failed": sum(
                1 for d in self.primary_build.policy.diagnostics if not d.passed
            ),
        }


def pack_bundle(
    root: str | Path = ".",
    *,
    bundle_id: str | None = None,
    output: str | Path | None = None,
    output_format: Literal["zip", "dir"] | None = None,
    selection: BuildSelection | None = None,
    attachments: tuple[str | Path, ...] = (),
    include_evidence: bool | None = None,
) -> BundleResult:
    """Validate, build, and package a production delivery bundle with SHA-256 manifest."""

    project = load_project(root)
    project_root = project.root
    manifest_bundles = project.manifest.bundles

    spec: BundleSpec | None = None
    resolved_bundle_id = bundle_id or "default"
    if bundle_id is not None:
        if bundle_id not in manifest_bundles:
            raise PresentationError(
                f"[QG-BUNDLE-SELECTION] unknown bundle {bundle_id!r}; "
                f"available: {sorted(manifest_bundles)}"
            )
        spec = manifest_bundles[bundle_id]
        resolved_bundle_id = bundle_id
    elif manifest_bundles:
        resolved_bundle_id = next(iter(manifest_bundles))
        spec = manifest_bundles[resolved_bundle_id]

    fmt: Literal["zip", "dir"] = output_format or (spec.format if spec else "zip")
    bundle_name = (
        (spec.name if spec and spec.name else "")
        or f"{project_root.name}-delivery-bundle"
    )
    if output is not None:
        out_raw = Path(output)
        output_path = out_raw.resolve() if out_raw.is_absolute() else (project_root / out_raw).resolve()
    elif spec is not None:
        output_path = _safe_project_target(project_root, spec.output)
    else:
        default_name = f"{project_root.name}-delivery-bundle.zip" if fmt == "zip" else f"{project_root.name}-delivery-bundle"
        output_path = (project_root / "dist" / default_name).resolve()

    if fmt == "zip" and output_path.suffix.lower() != ".zip":
        output_path = output_path.with_suffix(".zip")

    # Resolve primary BuildSelection
    effective_selection = selection or BuildSelection()
    if spec is not None:
        effective_selection = BuildSelection(
            draft_id=effective_selection.draft_id or spec.draft,
            channel_id=effective_selection.channel_id or spec.channel,
            profile_ids=effective_selection.profile_ids or spec.profiles,
        )

    primary_build = build(project_root, write_artifacts=True, selection=effective_selection)

    extra_results: list[tuple[str, BuildResult]] = []
    if spec is not None:
        for extra in spec.extra_builds:
            extra_sel = BuildSelection(
                draft_id=extra.draft,
                channel_id=extra.channel,
                profile_ids=extra.profiles,
            )
            extra_results.append(
                (extra.category, build(project_root, write_artifacts=True, selection=extra_sel))
            )

    # Collect archive payload map: archive_rel_path -> (category, source_kind, bytes)
    staged: dict[str, tuple[str, str, bytes]] = {}

    def add_file(archive_rel: str, category: str, source_kind: str, payload: bytes) -> None:
        norm = archive_rel.lstrip("/").replace("\\", "/")
        if norm in staged:
            # Avoid silent overwrite if two profiles share filename across builds
            stem, dot, suffix = norm.rpartition(".")
            if not dot:
                stem, suffix = norm, ""
            counter = 2
            while f"{stem}-{counter}{dot}{suffix}" in staged:
                counter += 1
            norm = f"{stem}-{counter}{dot}{suffix}"
        staged[norm] = (category, source_kind, payload)

    # 1. Primary compiled artifacts
    for profile_id, artifact in primary_build.artifacts.items():
        category = _FORMAT_CATEGORY.get(artifact.target_format, "01-正式报告")
        add_file(
            f"{category}/{artifact.path.name}",
            category,
            "artifact",
            artifact.path.read_bytes(),
        )

    # 2. Extra builds (e.g. internal review checklist)
    for category, extra_build in extra_results:
        for _, artifact in extra_build.artifacts.items():
            add_file(
                f"{category}/{artifact.path.name}",
                category,
                "extra_artifact",
                artifact.path.read_bytes(),
            )

    # 3. Configured attachments + ad-hoc CLI attachments
    attachment_specs: list[BundleAttachmentSpec] = list(spec.attachments) if spec else []
    for raw_attach in attachments:
        attachment_specs.append(
            BundleAttachmentSpec(source=Path(raw_attach), target="03-支撑材料", glob="*", required=True)
        )
    for att in attachment_specs:
        _collect_attachment(project_root, att, add_file)

    # 4. Validation & provenance evidence
    should_include_evidence = (
        include_evidence
        if include_evidence is not None
        else (spec.include_evidence if spec else True)
    )
    if should_include_evidence:
        validation_report = _build_validation_report(primary_build, [r for _, r in extra_results])
        add_file(
            "04-审校与溯源/validation-report.json",
            "04-审校与溯源",
            "evidence",
            json.dumps(validation_report, ensure_ascii=False, indent=2).encode("utf-8"),
        )
        for extra_evidence_rel in (
            "dist/evidence-summary.json",
            "data/review-verdict.json",
            ".atomdocs/evidence.json",
        ):
            candidate = project_root / extra_evidence_rel
            if candidate.is_file():
                add_file(
                    f"04-审校与溯源/{candidate.name}",
                    "04-审校与溯源",
                    "evidence",
                    candidate.read_bytes(),
                )

    review_check = verify_review_verdict(
        project_root,
        primary_build.content.fingerprint,
        draft_id=primary_build.selected_draft_id,
    )

    entries: list[BundleEntry] = [
        BundleEntry(
            archive_path=rel_path,
            category=category,
            source_kind=source_kind,
            size_bytes=len(payload),
            fingerprint=fingerprint_bytes(payload),
        )
        for rel_path, (category, source_kind, payload) in sorted(staged.items())
    ]

    git_commit = _git_head_sha(project_root)
    manifest_doc: dict[str, Any] = {
        "schema_version": "1",
        "bundle_id": resolved_bundle_id,
        "bundle_name": bundle_name,
        "bundle_version": spec.version if spec else "1",
        "project": project_root.name,
        "domain": project.plugin.id,
        "git_commit": git_commit,
        "selection": {
            "draft_id": primary_build.selected_draft_id,
            "channel_id": primary_build.selected_channel_id,
            "profile_ids": list(primary_build.selected_profile_ids),
        },
        "quality": {
            "passed": primary_build.quality.passed,
            "policy_total": len(primary_build.policy.diagnostics),
            "policy_failed": sum(
                1 for d in primary_build.policy.diagnostics if not d.passed
            ),
        },
        "agent_review": review_check.as_dict(),
        "entries": [entry.as_dict() for entry in entries],
    }

    manifest_bytes = json.dumps(manifest_doc, ensure_ascii=False, indent=2).encode("utf-8")
    readme_bytes = _build_readme(manifest_doc, entries).encode("utf-8")

    staged["manifest.json"] = ("根目录", "manifest", manifest_bytes)
    staged["README-交付说明.txt"] = ("根目录", "manifest", readme_bytes)

    final_entries = tuple(
        BundleEntry(
            archive_path=rel_path,
            category=category,
            source_kind=source_kind,
            size_bytes=len(payload),
            fingerprint=fingerprint_bytes(payload),
        )
        for rel_path, (category, source_kind, payload) in sorted(staged.items())
    )

    if fmt == "zip":
        bundle_fingerprint = _write_deterministic_zip(output_path, staged)
    else:
        bundle_fingerprint = _write_bundle_dir(output_path, staged)

    return BundleResult(
        bundle_id=resolved_bundle_id,
        bundle_name=bundle_name,
        output_path=output_path,
        format=fmt,
        fingerprint=bundle_fingerprint,
        entries=final_entries,
        primary_build=primary_build,
        extra_builds=tuple(r for _, r in extra_results),
        manifest=manifest_doc,
    )


def _collect_attachment(
    project_root: Path,
    spec: BundleAttachmentSpec,
    add_file: Any,
) -> None:
    source_path = _safe_project_target(project_root, spec.source)
    if not source_path.exists():
        if spec.required:
            raise PresentationError(
                f"[QG-BUNDLE-ATTACHMENT] required attachment source not found: {spec.source}"
            )
        return
    if source_path.is_file():
        add_file(
            f"{spec.target}/{source_path.name}",
            spec.target,
            "attachment",
            source_path.read_bytes(),
        )
        return
    matched = sorted(
        path
        for path in source_path.rglob(spec.glob)
        if path.is_file() and not path.name.startswith(".") and path.name != ".DS_Store"
    )
    if not matched and spec.required:
        raise PresentationError(
            f"[QG-BUNDLE-ATTACHMENT] no files matched attachment {spec.source} ({spec.glob})"
        )
    for file_path in matched:
        rel = file_path.relative_to(source_path).as_posix()
        add_file(
            f"{spec.target}/{rel}",
            spec.target,
            "attachment",
            file_path.read_bytes(),
        )


def _safe_project_target(project_root: Path, relative: Path) -> Path:
    root = project_root.resolve()
    target = (root / relative).resolve() if not relative.is_absolute() else relative.resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise PresentationError(
            f"[QG-BUNDLE-PATH] path escapes project root: {relative}"
        ) from exc
    return target


def _build_validation_report(
    primary: BuildResult,
    extras: list[BuildResult],
) -> dict[str, Any]:
    return {
        "schema_version": "1",
        "project": str(primary.project.root),
        "domain": primary.project.plugin.id,
        "quality_passed": primary.quality.passed,
        "object_count": len(primary.objects),
        "record_count": len(primary.project.records),
        "policy": {
            "total": len(primary.policy.diagnostics),
            "passed": sum(1 for d in primary.policy.diagnostics if d.passed),
            "failed": sum(1 for d in primary.policy.diagnostics if not d.passed),
            "diagnostics": [d.as_dict() for d in primary.policy.diagnostics],
        },
        "artifacts": [
            {
                "profile_id": pid,
                "target_format": art.target_format,
                "path": str(art.path.name),
                "fingerprint": art.fingerprint,
                "renderer": art.renderer,
                "renderer_version": art.renderer_version,
            }
            for pid, art in primary.artifacts.items()
        ],
        "extra_builds": [
            {
                "draft_id": item.selected_draft_id,
                "channel_id": item.selected_channel_id,
                "artifacts": [art.path.name for art in item.artifacts.values()],
            }
            for item in extras
        ],
    }


def _build_readme(manifest: dict[str, Any], entries: list[BundleEntry]) -> str:
    lines = [
        f"交付包名称：{manifest['bundle_name']}",
        f"交付包标识：{manifest['bundle_id']}（版本 v{manifest['bundle_version']}）",
        f"所属工程：{manifest['project']}（领域：{manifest['domain']}）",
        f"Git 提交：{manifest['git_commit'] or '未检测到 Git 仓库'}",
        f"质量门禁：{'通过' if manifest['quality']['passed'] else '未通过'} "
        f"（规则总数 {manifest['quality']['policy_total']}，失败 {manifest['quality']['policy_failed']}）",
        f"独立审校：{manifest.get('agent_review', {}).get('message', '未执行')}",
        "",
        "目录与文件清单：",
        "-" * 72,
    ]
    for idx, entry in enumerate(entries, start=1):
        size_kb = entry.size_bytes / 1024.0
        lines.append(
            f"{idx:02d}. [{entry.category}] {entry.archive_path} "
            f"({size_kb:.1f} KB, {entry.fingerprint[:19]}...)"
        )
    lines.extend(
        [
            "-" * 72,
            "完整 SHA-256 校验指纹见根目录 manifest.json。",
        ]
    )
    return "\n".join(lines) + "\n"


def _write_deterministic_zip(
    output_path: Path,
    staged: dict[str, tuple[str, str, bytes]],
) -> str:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=output_path.parent,
            prefix=f".{output_path.name}.",
            delete=False,
        ) as stream:
            tmp_path = Path(stream.name)
            with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for rel_path in sorted(staged):
                    _, _, payload = staged[rel_path]
                    info = zipfile.ZipInfo(rel_path, date_time=(2026, 1, 1, 0, 0, 0))
                    info.compress_type = zipfile.ZIP_DEFLATED
                    info.external_attr = 0o644 << 16
                    archive.writestr(info, payload)
        tmp_path.replace(output_path)
    except OSError as exc:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise PresentationError(f"[QG-BUNDLE-WRITE] cannot write bundle {output_path}: {exc}") from exc
    return fingerprint_bytes(output_path.read_bytes())


def _write_bundle_dir(
    output_path: Path,
    staged: dict[str, tuple[str, str, bytes]],
) -> str:
    if output_path.exists():
        shutil.rmtree(output_path)
    output_path.mkdir(parents=True, exist_ok=True)
    digest_parts: list[bytes] = []
    for rel_path in sorted(staged):
        _, _, payload = staged[rel_path]
        target = output_path / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        digest_parts.append(rel_path.encode("utf-8") + b"\0" + fingerprint_bytes(payload).encode("utf-8") + b"\n")
    return fingerprint_bytes(b"".join(digest_parts))


def _git_head_sha(project_root: Path) -> str | None:
    try:
        completed = subprocess.run(
            ["git", "-C", str(project_root), "rev-parse", "--short=12", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if completed.returncode == 0:
            return completed.stdout.strip() or None
    except OSError:
        return None
    return None
