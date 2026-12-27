"""CLI adapter for Core's format-neutral Style Normalization API."""

from __future__ import annotations

import argparse
import json
import sys

from atomdocs import (
    AtomDocsError,
    inspect_styles,
    normalize_styles,
    verify_style_normalization,
)


def run_style_inspect(args: argparse.Namespace) -> int:
    try:
        result = inspect_styles(args.source)
        payload = {
            "schema_version": "1",
            "command": "style.inspect",
            "status": "succeeded",
            "source": str(result.source),
            "normalizer": {
                "id": result.normalizer,
                "version": result.normalizer_version,
            },
            "source_fingerprint": result.source_fingerprint,
            "graph_fingerprint": result.graph_fingerprint,
            "style_domain_fingerprint": result.style_domain_fingerprint,
            "package_parts": list(result.package_parts),
            "element_count": result.element_count,
            "free_style_element_count": result.free_style_element_count,
            "coverage": result.coverage,
            "diagnostics": list(result.diagnostics),
        }
        return _success(payload, args.json_output, f"Inspected styles: {result.source}")
    except (AtomDocsError, ValueError) as exc:
        return _failure("style.inspect", args.source, None, exc, args.json_output)


def run_style_normalize(args: argparse.Namespace) -> int:
    try:
        result = normalize_styles(
            args.source,
            args.output,
            qualification_backend=args.renderer,
            dpi=args.dpi,
            replace=args.replace,
        )
        payload = {
            "schema_version": "1",
            "command": "style.normalize",
            "status": "succeeded",
            "source": str(result.source),
            "output": str(result.output),
            "normalizer": {
                "id": result.normalizer,
                "version": result.normalizer_version,
            },
            "renderer": {
                "id": result.qualification_backend,
                "version": result.qualification_backend_version,
            },
            "dpi": result.dpi,
            "changed_pixels": result.changed_pixels,
            "element_count": result.element_count,
            "registered_style_count": result.registered_style_count,
            "physical_recipe_count": result.physical_recipe_count,
            "free_style_element_count": result.free_style_element_count,
            "environment_fingerprint": result.environment_fingerprint,
            "style_domain_fingerprint": result.style_domain_fingerprint,
            "assets": {name: str(path) for name, path in result.assets},
            "asset_fingerprints": dict(result.asset_fingerprints),
        }
        if args.json_output:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(
                f"Normalized style architecture: {result.output} "
                f"({result.qualification_backend}, "
                f"{result.changed_pixels} changed pixels)"
            )
        return 0
    except (AtomDocsError, ValueError) as exc:
        if args.json_output:
            diagnostic = (
                exc.diagnostic.as_dict()
                if isinstance(exc, AtomDocsError)
                else {"code": "ATOMDOCS-VALUE-ERROR", "message": str(exc)}
            )
            print(
                json.dumps(
                    {
                        "schema_version": "1",
                        "command": "style.normalize",
                        "status": "failed",
                        "source": str(args.source.resolve()),
                        "output": str(args.output.resolve()),
                        "diagnostic": diagnostic,
                    },
                    ensure_ascii=False,
                )
            )
        else:
            code = exc.diagnostic.code if isinstance(exc, AtomDocsError) else "ATOMDOCS-VALUE-ERROR"
            print(f"ERROR [{code}]: {exc}", file=sys.stderr)
        return 1


def run_style_verify(args: argparse.Namespace) -> int:
    try:
        result = verify_style_normalization(
            args.reference,
            args.candidate,
            qualification_backend=args.renderer,
            dpi=args.dpi,
        )
        payload = {
            "schema_version": "1",
            "command": "style.verify",
            "status": "succeeded" if result.exact else "failed",
            "reference": str(result.reference),
            "candidate": str(result.candidate),
            "normalizer": {
                "id": result.normalizer,
                "version": result.normalizer_version,
            },
            "renderer": {
                "id": result.qualification_backend,
                "version": result.qualification_backend_version,
            },
            "dpi": result.dpi,
            "reference_pages": result.reference_pages,
            "candidate_pages": result.candidate_pages,
            "changed_pixels": result.changed_pixels,
            "exact": result.exact,
            "environment_fingerprint": result.environment_fingerprint,
        }
        if args.json_output:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(
                f"Style verification {'passed' if result.exact else 'failed'}: "
                f"{result.changed_pixels} changed pixels"
            )
        return 0 if result.exact else 1
    except (AtomDocsError, ValueError) as exc:
        return _failure(
            "style.verify", args.reference, args.candidate, exc, args.json_output
        )


def _success(payload: dict, json_output: bool, message: str) -> int:
    print(json.dumps(payload, ensure_ascii=False) if json_output else message)
    return 0


def _failure(
    command: str,
    source: object,
    output: object | None,
    exc: Exception,
    json_output: bool,
) -> int:
    diagnostic = (
        exc.diagnostic.as_dict()
        if isinstance(exc, AtomDocsError)
        else {"code": "ATOMDOCS-VALUE-ERROR", "message": str(exc)}
    )
    if json_output:
        payload = {
            "schema_version": "1",
            "command": command,
            "status": "failed",
            "source": str(source),
            "diagnostic": diagnostic,
        }
        if output is not None:
            payload["output"] = str(output)
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(f"ERROR [{diagnostic['code']}]: {exc}", file=sys.stderr)
    return 1
