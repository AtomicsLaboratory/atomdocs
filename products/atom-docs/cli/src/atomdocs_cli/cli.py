"""Command-line adapter for the AtomDocs Core SDK."""

from __future__ import annotations

import argparse
import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from atomdocs import (
    AtomDocsError,
    BuildResult,
    BuildSelection,
    Diagnostic,
    collect_findings,
    build,
    pack_bundle,
    prepare_review_packet,
    record_review_verdict,
    validate,
)
from .mcp_server import run_stdio_mcp_server, write_mcp_config
from .notify import SUPPORTED_CHANNELS, send_notification
from .review_store import load_review_comments
from .review_ui import create_review_server, export_static_review_html
from .scaffold import SUPPORTED_TEMPLATES, init_project
from .style_normalization import (
    run_style_inspect,
    run_style_normalize,
    run_style_verify,
)


JSON_SCHEMA_VERSION = "1"


def _distribution_version() -> str:
    try:
        return version("atomdocs-cli")
    except PackageNotFoundError:
        return "unknown"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atomdocs",
        description="Compile local YAML records into document artifacts",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {_distribution_version()}",
    )
    subcommands = parser.add_subparsers(dest="command", required=True)
    build_parser = subcommands.add_parser(
        "build",
        help="build one local AtomDocs project",
    )
    _project_arguments(build_parser)
    build_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="compile and render without writing artifacts",
    )
    validate_parser = subcommands.add_parser(
        "validate",
        help="validate one local AtomDocs project without writing artifacts",
    )
    _project_arguments(validate_parser)
    pack_parser = subcommands.add_parser(
        "pack",
        help="validate, build, and package a production delivery bundle (.zip or directory)",
    )
    _project_arguments(pack_parser)
    pack_parser.add_argument(
        "--bundle",
        dest="bundle_id",
        default=None,
        help="named bundle declared under bundles: in atomdocs.yaml",
    )
    pack_parser.add_argument(
        "--output",
        "-o",
        dest="output_path",
        type=Path,
        default=None,
        help="override output .zip path or directory path",
    )
    pack_parser.add_argument(
        "--format",
        dest="bundle_format",
        choices=("zip", "dir"),
        default=None,
        help="delivery bundle format (default: bundle manifest setting or zip)",
    )
    pack_parser.add_argument(
        "--attach",
        dest="attachments",
        action="append",
        default=[],
        help="extra project-relative file or directory to include under 03-支撑材料/ (repeatable)",
    )
    pack_parser.add_argument(
        "--no-evidence",
        action="store_true",
        help="exclude validation-report.json and evidence summaries from the bundle",
    )
    review_parser = subcommands.add_parser(
        "review",
        help="prepare, record, or inspect fingerprint-bound independent Agent Review verdicts",
    )
    review_commands = review_parser.add_subparsers(
        dest="review_command",
        required=True,
    )
    review_prepare = review_commands.add_parser(
        "prepare",
        help="emit an isolated review packet with current content fingerprint and rubric",
    )
    review_prepare.add_argument("project", nargs="?", default=".", type=Path)
    review_prepare.add_argument("--draft", dest="draft_id", default=None)
    review_prepare.add_argument("--json", action="store_true", dest="json_output")

    review_record = review_commands.add_parser(
        "record",
        help="validate and persist an independent Reviewer Agent verdict JSON",
    )
    review_record.add_argument("project", nargs="?", default=".", type=Path)
    review_record.add_argument("--file", "-f", dest="verdict_file", required=True, type=Path)
    review_record.add_argument("--json", action="store_true", dest="json_output")

    review_status = review_commands.add_parser(
        "status",
        help="verify whether the current compiled draft has a valid non-stale review signoff",
    )
    review_status.add_argument("project", nargs="?", default=".", type=Path)
    review_status.add_argument("--draft", dest="draft_id", default=None)
    review_status.add_argument("--json", action="store_true", dest="json_output")

    review_serve = review_commands.add_parser(
        "serve",
        help="start the Git-native interactive Review & Annotation UI server",
    )
    review_serve.add_argument("project", nargs="?", default=".", type=Path)
    review_serve.add_argument("--draft", dest="draft_id", default=None)
    review_serve.add_argument("--host", default="127.0.0.1")
    review_serve.add_argument("--port", type=int, default=4321)
    review_serve.add_argument(
        "--public-url",
        dest="public_url",
        default=None,
        help="external URL used in Feishu notification buttons (default: http://<host>:<port>)",
    )
    review_serve.add_argument(
        "--webhook",
        dest="webhook_url",
        default=None,
        help="Feishu custom bot webhook URL (or set ATOMDOCS_FEISHU_WEBHOOK)",
    )
    review_serve.add_argument(
        "--secret",
        dest="secret",
        default=None,
        help="optional Feishu custom bot signing secret (or set ATOMDOCS_FEISHU_SECRET)",
    )
    review_serve.add_argument(
        "--notify-on-start",
        action="store_true",
        help="push a Feishu review card immediately after server starts",
    )
    review_serve.add_argument(
        "--auto-commit",
        action="store_true",
        help="auto-commit review data files when a verdict is submitted",
    )

    review_export = review_commands.add_parser(
        "export",
        help="export a self-contained static review.html snapshot",
    )
    review_export.add_argument("project", nargs="?", default=".", type=Path)
    review_export.add_argument("--draft", dest="draft_id", default=None)
    review_export.add_argument("--output", "-o", dest="output_path", type=Path, default=None)
    review_export.add_argument("--review-url", dest="review_url", default=None)
    review_export.add_argument("--json", action="store_true", dest="json_output")

    review_comments = review_commands.add_parser(
        "comments",
        help="list Git-persisted human review annotations from data/review-comments.json",
    )
    review_comments.add_argument("project", nargs="?", default=".", type=Path)
    review_comments.add_argument(
        "--status",
        dest="comment_status",
        choices=("all", "open", "resolved"),
        default="all",
    )
    review_comments.add_argument("--json", action="store_true", dest="json_output")

    notify_parser = subcommands.add_parser(
        "notify",
        help="push a structured review/gate card to Feishu (Interactive Card 2.0)",
    )
    notify_parser.add_argument("project", nargs="?", default=".", type=Path)
    notify_parser.add_argument(
        "--channel",
        dest="notify_channel",
        choices=SUPPORTED_CHANNELS,
        default="feishu",
        help="target IM channel (default: feishu)",
    )
    notify_parser.add_argument(
        "--webhook",
        dest="webhook_url",
        default=None,
        help="target webhook URL (defaults to ATOMDOCS_FEISHU_WEBHOOK / FEISHU_WEBHOOK_URL)",
    )
    notify_parser.add_argument(
        "--secret",
        dest="secret",
        default=None,
        help="optional webhook signing secret (defaults to ATOMDOCS_FEISHU_SECRET)",
    )
    notify_parser.add_argument(
        "--review-url",
        dest="review_url",
        default=None,
        help="URL opened by the primary '进入在线审阅与批注' button",
    )
    notify_parser.add_argument(
        "--repo-url",
        dest="repo_url",
        default=None,
        help="override auto-detected Git repository URL",
    )
    notify_parser.add_argument("--draft", dest="draft_id", default=None)
    notify_parser.add_argument(
        "--event",
        choices=("build", "review_updated", "approved", "changes_requested"),
        default="build",
        help="notification event type (default: build)",
    )
    notify_parser.add_argument(
        "--note",
        default=None,
        help="optional short note displayed in the card body",
    )
    notify_parser.add_argument(
        "--output",
        "-o",
        dest="output_path",
        type=Path,
        default=None,
        help="optional file path to save the rendered card JSON payload",
    )
    notify_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="render the card payload without posting to the webhook",
    )
    notify_parser.add_argument("--json", action="store_true", dest="json_output")
    style_parser = subcommands.add_parser(
        "style",
        help="inspect, normalize, and verify document style architecture",
    )
    style_commands = style_parser.add_subparsers(
        dest="style_command",
        required=True,
    )
    inspect_parser = style_commands.add_parser(
        "inspect",
        help="inspect the complete style fact graph of a document",
    )
    inspect_parser.add_argument("source", type=Path)
    inspect_parser.add_argument("--json", action="store_true", dest="json_output")
    normalize_parser = style_commands.add_parser(
        "normalize",
        help="normalize a DOCX and require exact renderer regression",
    )
    normalize_parser.add_argument("source", type=Path)
    normalize_parser.add_argument("--output", "-o", required=True, type=Path)
    normalize_parser.add_argument(
        "--renderer",
        default=None,
        help="require one regression backend (default: highest-priority available)",
    )
    normalize_parser.add_argument("--dpi", type=int, default=144)
    normalize_parser.add_argument(
        "--replace",
        action="store_true",
        help="replace an existing output only after the candidate qualifies",
    )
    normalize_parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="emit one versioned JSON result",
    )
    verify_parser = style_commands.add_parser(
        "verify",
        help="require exact rendered equivalence for a normalized document",
    )
    verify_parser.add_argument("reference", type=Path)
    verify_parser.add_argument("candidate", type=Path)
    verify_parser.add_argument("--renderer", default=None)
    verify_parser.add_argument("--dpi", type=int, default=144)
    verify_parser.add_argument("--json", action="store_true", dest="json_output")
    mcp_parser = subcommands.add_parser(
        "mcp",
        help="run the standard stdio MCP server or initialize host MCP config",
    )
    mcp_parser.add_argument(
        "-p",
        "--project",
        default=".",
        type=Path,
        help="AtomDocs project or workspace root directory (default: current directory)",
    )
    mcp_parser.add_argument(
        "--init-config",
        nargs="?",
        const="__DEFAULT__",
        default=None,
        metavar="PATH",
        help="write a standard MCP host config file (default: <project>/.vscode/mcp.json)",
    )
    mcp_parser.add_argument(
        "--force",
        action="store_true",
        help="overwrite existing MCP config file when used with --init-config",
    )
    init_parser = subcommands.add_parser(
        "init",
        help="initialize an AtomDocs v2 project (requires atomdocs-cli[scaffold])",
    )
    init_parser.add_argument(
        "project",
        nargs="?",
        default=".",
        type=Path,
        help="target directory to initialize (default: current directory)",
    )
    init_parser.add_argument(
        "--template",
        choices=SUPPORTED_TEMPLATES,
        default="minimal",
        help="project scaffold template (default: minimal)",
    )
    init_parser.add_argument(
        "--name",
        dest="project_name",
        default=None,
        help="human-readable project name",
    )
    init_parser.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing atomdocs.yaml project",
    )
    init_parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="emit one versioned JSON result",
    )
    return parser


def _project_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("project", nargs="?", default=".", type=Path)
    parser.add_argument(
        "--draft",
        dest="draft_id",
        help="compile one Content Draft by stable id",
    )
    parser.add_argument(
        "--channel",
        dest="channel_id",
        help="compile through one Target Channel by stable id",
    )
    parser.add_argument(
        "--profile",
        dest="profile_ids",
        action="append",
        default=[],
        help="select one Presentation Profile; repeat to select multiple profiles",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="emit one versioned JSON result",
    )


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "init":
        try:
            payload = init_project(
                args.project,
                template=args.template,
                project_name=args.project_name,
                force=args.force,
            )
        except (AtomDocsError, ValueError, OSError) as exc:
            if args.json_output:
                failure: dict[str, Any] = {"status": "failed", "error": str(exc)}
                if isinstance(exc, AtomDocsError):
                    failure["diagnostic"] = exc.diagnostic.as_dict()
                    failure["findings"] = collect_findings(exc)
                print(json.dumps(failure, ensure_ascii=False))
            else:
                print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        if args.json_output:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(
                f"Initialized AtomDocs project ({payload['template']}): "
                f"{payload['project']} ({payload['file_count']} files)"
            )
        return 0
    if args.command == "mcp":
        if args.init_config is not None:
            config_path = (
                None
                if args.init_config == "__DEFAULT__"
                else Path(args.init_config)
            )
            try:
                written = write_mcp_config(
                    args.project,
                    config_path=config_path,
                    force=args.force,
                )
            except (FileExistsError, OSError) as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                return 1
            print(f"Wrote MCP config: {written}")
            return 0
        return run_stdio_mcp_server(args.project)
    if args.command == "style":
        return {
            "inspect": run_style_inspect,
            "normalize": run_style_normalize,
            "verify": run_style_verify,
        }[args.style_command](args)
    if args.command == "notify":
        try:
            res = send_notification(
                args.project,
                channel=args.notify_channel,
                webhook_url=args.webhook_url,
                secret=args.secret,
                review_url=args.review_url,
                repo_url=args.repo_url,
                draft_id=args.draft_id,
                event=args.event,
                note=args.note,
                dry_run=args.dry_run,
                output_json=args.output_path,
            )
            if args.json_output:
                print(
                    json.dumps(
                        {
                            "schema_version": JSON_SCHEMA_VERSION,
                            "command": "notify",
                            "status": "succeeded",
                            **res,
                        },
                        ensure_ascii=False,
                    )
                )
            else:
                mode = "DRY-RUN" if args.dry_run else "SENT"
                summary = res["summary"]
                saved = f" -> {res['output_json']}" if res["output_json"] else ""
                print(
                    f"[{mode}] Feishu card ({res['event']}) for {summary['project_title']}: "
                    f"gate={'PASS' if summary['validation']['passed'] else 'FAIL'}, "
                    f"pending_conflicts={summary['decisions']['pending']}, "
                    f"open_comments={summary['comments']['open']}{saved}"
                )
            return 0
        except (AtomDocsError, ValueError, RuntimeError, OSError) as exc:
            diagnostic = (
                exc.diagnostic
                if isinstance(exc, AtomDocsError)
                else Diagnostic(
                    code="ATOMDOCS-NOTIFY-ERROR",
                    category=type(exc).__name__,
                    message=str(exc),
                )
            )
            if args.json_output:
                print(json.dumps(_failure("notify", bool(args.dry_run), args.project, diagnostic), ensure_ascii=False))
            else:
                print(f"ERROR [{diagnostic.code}]: {diagnostic.message}", file=sys.stderr)
            return 1
    if args.command == "review":
        try:
            if args.review_command == "serve":
                server, cfg, url = create_review_server(
                    args.project,
                    host=args.host,
                    port=args.port,
                    draft_id=args.draft_id,
                    public_url=args.public_url,
                    webhook_url=args.webhook_url,
                    secret=args.secret,
                    auto_commit=args.auto_commit,
                )
                print(f"AtomDocs Review UI running at {url} (project: {cfg.project_root})")
                if args.notify_on_start:
                    try:
                        res = send_notification(
                            cfg.project_root,
                            channel="feishu",
                            webhook_url=cfg.webhook_url or None,
                            secret=cfg.secret or None,
                            review_url=url,
                            draft_id=cfg.draft_id,
                            event="build",
                            dry_run=not bool(cfg.webhook_url),
                        )
                        if res["delivery"]["delivered"]:
                            print("Pushed Feishu review card successfully.")
                        else:
                            print("No Feishu webhook configured; skipped live push (--webhook or ATOMDOCS_FEISHU_WEBHOOK).")
                    except Exception as notify_exc:
                        print(f"WARNING: Feishu notify-on-start failed: {notify_exc}", file=sys.stderr)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
                finally:
                    server.server_close()
                return 0
            if args.review_command == "export":
                target = export_static_review_html(
                    args.project,
                    output=args.output_path,
                    draft_id=args.draft_id,
                    review_url=args.review_url,
                )
                if args.json_output:
                    print(
                        json.dumps(
                            {
                                "schema_version": JSON_SCHEMA_VERSION,
                                "command": "review.export",
                                "status": "succeeded",
                                "path": str(target),
                            },
                            ensure_ascii=False,
                        )
                    )
                else:
                    print(f"Exported static AtomDocs Review UI: {target}")
                return 0
            if args.review_command == "comments":
                comments = load_review_comments(args.project)
                if args.comment_status != "all":
                    comments = [c for c in comments if c.status == args.comment_status]
                if args.json_output:
                    print(
                        json.dumps(
                            {
                                "schema_version": JSON_SCHEMA_VERSION,
                                "command": "review.comments",
                                "status": "succeeded",
                                "count": len(comments),
                                "comments": [c.model_dump(mode="json") for c in comments],
                            },
                            ensure_ascii=False,
                        )
                    )
                else:
                    if not comments:
                        print("No human review comments recorded.")
                    for c in comments:
                        print(f"[{c.status}] {c.id} ({c.severity}/{c.dimension}) {c.location} - {c.author}: {c.comment}")
                return 0
            if args.review_command == "prepare":
                if args.json_output:
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                        packet = prepare_review_packet(args.project, draft_id=args.draft_id)
                    print(json.dumps({"schema_version": JSON_SCHEMA_VERSION, "command": "review.prepare", "status": "succeeded", **packet}, ensure_ascii=False))
                else:
                    packet = prepare_review_packet(args.project, draft_id=args.draft_id)
                    print(
                        f"Review packet ready for {packet['project_name']} ({packet['draft_id']}): "
                        f"fingerprint={packet['content_fingerprint']}, "
                        f"chapters={packet['stats']['chapter_count']}, "
                        f"chars={packet['stats']['total_chars']}"
                    )
                return 0
            if args.review_command == "record":
                raw = json.loads(args.verdict_file.read_text(encoding="utf-8"))
                verdict, target_path, fp = record_review_verdict(args.project, raw)
                if args.json_output:
                    print(
                        json.dumps(
                            {
                                "schema_version": JSON_SCHEMA_VERSION,
                                "command": "review.record",
                                "status": "succeeded",
                                "path": str(target_path),
                                "fingerprint": fp,
                                "verdict": verdict.model_dump(mode="json"),
                            },
                            ensure_ascii=False,
                        )
                    )
                else:
                    print(
                        f"Recorded review verdict ({verdict.verdict}) for {verdict.draft_id}: {target_path}"
                    )
                return 0
            # status
            if args.json_output:
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    packet = prepare_review_packet(args.project, draft_id=args.draft_id)
                status_info = packet["current_review_status"]
                print(json.dumps({"schema_version": JSON_SCHEMA_VERSION, "command": "review.status", **status_info}, ensure_ascii=False))
            else:
                packet = prepare_review_packet(args.project, draft_id=args.draft_id)
                status_info = packet["current_review_status"]
                print(f"[{status_info['status']}] {status_info['message']}")
            return 0 if status_info["passed"] else 1
        except (AtomDocsError, ValueError, OSError, json.JSONDecodeError) as exc:
            diagnostic = (
                exc.diagnostic
                if isinstance(exc, AtomDocsError)
                else Diagnostic(
                    code="ATOMDOCS-REVIEW-ERROR",
                    category=type(exc).__name__,
                    message=str(exc),
                )
            )
            if args.json_output:
                print(json.dumps(_failure("review", False, args.project, diagnostic), ensure_ascii=False))
            else:
                print(f"ERROR [{diagnostic.code}]: {diagnostic.message}", file=sys.stderr)
            return 1
    if args.command == "pack":
        selection = BuildSelection(
            draft_id=args.draft_id,
            channel_id=args.channel_id,
            profile_ids=tuple(args.profile_ids),
        )
        try:
            if args.json_output:
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    bundle_result = pack_bundle(
                        args.project,
                        bundle_id=args.bundle_id,
                        output=args.output_path,
                        output_format=args.bundle_format,
                        selection=selection,
                        attachments=tuple(args.attachments),
                        include_evidence=False if args.no_evidence else None,
                    )
            else:
                bundle_result = pack_bundle(
                    args.project,
                    bundle_id=args.bundle_id,
                    output=args.output_path,
                    output_format=args.bundle_format,
                    selection=selection,
                    attachments=tuple(args.attachments),
                    include_evidence=False if args.no_evidence else None,
                )
            if args.json_output:
                print(
                    json.dumps(
                        {
                            "schema_version": JSON_SCHEMA_VERSION,
                            "command": "pack",
                            "status": "succeeded",
                            **bundle_result.as_dict(),
                        },
                        ensure_ascii=False,
                    )
                )
            else:
                print(
                    f"Packed bundle {bundle_result.bundle_id} ({bundle_result.format}): "
                    f"{bundle_result.output_path} "
                    f"[{len(bundle_result.entries)} files, {bundle_result.fingerprint}]"
                )
            return 0
        except (AtomDocsError, ValueError) as exc:
            diagnostic = (
                exc.diagnostic
                if isinstance(exc, AtomDocsError)
                else Diagnostic(
                    code="ATOMDOCS-VALUE-ERROR",
                    category=type(exc).__name__,
                    message=str(exc),
                )
            )
            if args.json_output:
                print(
                    json.dumps(
                        _failure("pack", False, args.project, diagnostic),
                        ensure_ascii=False,
                    )
                )
            else:
                layer = f" layer={diagnostic.layer}" if diagnostic.layer else ""
                print(
                    f"ERROR [{diagnostic.code}]{layer}: {diagnostic.message}",
                    file=sys.stderr,
                )
            return 1
    dry_run = args.command == "validate" or getattr(args, "dry_run", False)
    selection = BuildSelection(
        draft_id=args.draft_id,
        channel_id=args.channel_id,
        profile_ids=tuple(args.profile_ids),
    )
    try:
        if args.json_output:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                result = (
                    validate(args.project, selection=selection)
                    if dry_run
                    else build(args.project, selection=selection)
                )
        else:
            result = (
                validate(args.project, selection=selection)
                if dry_run
                else build(args.project, selection=selection)
            )
        if args.json_output:
            print(
                json.dumps(
                    _success(args.command, dry_run, result),
                    ensure_ascii=False,
                )
            )
        elif dry_run:
            for profile_id, target in result.targets.items():
                print(
                    f"Validated {profile_id}: {target.target_format} "
                    f"({target.fingerprint})"
                )
        else:
            for profile_id, artifact in result.artifacts.items():
                print(f"Built {profile_id}: {artifact.path}")
        return 0
    except (AtomDocsError, ValueError) as exc:
        diagnostic = (
            exc.diagnostic
            if isinstance(exc, AtomDocsError)
            else Diagnostic(
                code="ATOMDOCS-VALUE-ERROR",
                category=type(exc).__name__,
                message=str(exc),
            )
        )
        if args.json_output:
            print(
                json.dumps(
                    {
                        **_failure(args.command, dry_run, args.project, diagnostic),
                        "findings": (
                            collect_findings(exc) if isinstance(exc, AtomDocsError)
                            else [diagnostic.as_dict()]
                        ),
                    },
                    ensure_ascii=False,
                )
            )
        else:
            layer = f" layer={diagnostic.layer}" if diagnostic.layer else ""
            print(
                f"ERROR [{diagnostic.code}]{layer}: {diagnostic.message}",
                file=sys.stderr,
            )
        return 1


def _success(
    command: str,
    dry_run: bool,
    result: BuildResult,
) -> dict[str, object]:
    return {
        "schema_version": JSON_SCHEMA_VERSION,
        "command": command,
        "status": "succeeded",
        "dry_run": dry_run,
        "project": str(result.project.root),
        "findings": collect_findings(result),
        "selection": {
            "draft_id": result.selected_draft_id,
            "channel_id": result.selected_channel_id,
            "profile_ids": list(result.selected_profile_ids),
        },
        "profiles": [
            {
                "id": profile_id,
                "target_format": target.target_format,
                "target_document": {
                    "syntax": target.syntax,
                    "fingerprint": target.fingerprint,
                },
                "artifact": (
                    {
                        "path": str(artifact.path),
                        "fingerprint": artifact.fingerprint,
                    }
                    if (artifact := result.artifacts.get(profile_id)) is not None
                    else None
                ),
            }
            for profile_id, target in result.targets.items()
        ],
    }


def _failure(
    command: str,
    dry_run: bool,
    project: Path,
    diagnostic: Diagnostic,
) -> dict[str, object]:
    return {
        "schema_version": JSON_SCHEMA_VERSION,
        "command": command,
        "status": "failed",
        "dry_run": dry_run,
        "project": str(project.resolve()),
        "diagnostic": diagnostic.as_dict(),
    }


if __name__ == "__main__":
    raise SystemExit(main())
