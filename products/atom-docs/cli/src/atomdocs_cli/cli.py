"""Command-line adapter for the AtomDocs Core SDK."""

from __future__ import annotations

import argparse
import io
import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from atomdocs import (
    AtomDocsError,
    BuildResult,
    BuildSelection,
    Diagnostic,
    build,
    validate,
)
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
    if args.command == "style":
        return {
            "inspect": run_style_inspect,
            "normalize": run_style_normalize,
            "verify": run_style_verify,
        }[args.style_command](args)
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
                    _failure(args.command, dry_run, args.project, diagnostic),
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
