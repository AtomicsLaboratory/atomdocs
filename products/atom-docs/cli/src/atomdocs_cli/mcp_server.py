"""Standard Model Context Protocol (MCP) server over stdio for AtomDocs.

Exposes deterministic document-engineering and dataset-modeling capabilities
(project inspection, ontology/class schemas, object & provenance queries,
validation, diagnostics, publication build, and fingerprint-guarded source
editing with post-edit validation) to Antigravity IDE, VS Code, Claude Code,
and external AI agents.
"""

from __future__ import annotations

import io
import json
import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, BinaryIO

from atomdocs import (
    AtomDocsError,
    BuildResult,
    BuildSelection,
    Class,
    Diagnostic,
    collect_findings,
    LoadedProject,
    Object,
    build,
    fingerprint_bytes,
    load_project,
    pack_bundle,
    prepare_review_packet,
    record_review_verdict,
    validate,
)
from .notify import SUPPORTED_CHANNELS, send_notification
from .review_store import load_decisions, load_review_comments
from .scaffold import SUPPORTED_TEMPLATES, init_project

MCP_PROTOCOL_VERSION = "2025-03-26"
SERVER_NAME = "atomdocs-mcp"
MAX_SOURCE_BYTES = 2 * 1024 * 1024


def _server_version() -> str:
    try:
        return version("atomdocs-cli")
    except PackageNotFoundError:
        return "1.0.0"


def _tool_definitions() -> list[dict[str, Any]]:
    return [
        {
            "name": "atomdocs_project_info",
            "description": (
                "Inspect an AtomDocs project manifest, domain, datasets, drafts, "
                "channels, presentation profiles, and declared exports."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Optional project path inside server root (defaults to root).",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "openWorldHint": False},
        },
        {
            "name": "atomdocs_list_classes",
            "description": (
                "List domain ontology classes (Pydantic schemas), including input/computed "
                "fields, type annotations, relations, and derivation formulas."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Optional project path inside server root.",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "openWorldHint": False},
        },
        {
            "name": "atomdocs_list_objects",
            "description": (
                "List validated domain objects materialized from project sources, "
                "optionally filtered by class_id."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Optional project path inside server root.",
                    },
                    "class_id": {
                        "type": "string",
                        "description": "Optional ontology class ID filter.",
                    },
                    "include_properties": {
                        "type": "boolean",
                        "description": "Include all property values and source locators (default: false).",
                    },
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 500,
                        "description": "Maximum number of objects to return (default: 100).",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "openWorldHint": False},
        },
        {
            "name": "atomdocs_get_object",
            "description": (
                "Retrieve one materialized domain object by object_id, including "
                "all properties, source provenance locators, and computed derivations."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "object_id": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Stable object ID from atomdocs_list_objects.",
                    },
                    "path": {
                        "type": "string",
                        "description": "Optional project path inside server root.",
                    },
                },
                "required": ["object_id"],
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "openWorldHint": False},
        },
        {
            "name": "atomdocs_list_sources",
            "description": (
                "List declared datasets and source files in the AtomDocs project "
                "along with existence status and file paths."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Optional project path inside server root.",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "openWorldHint": False},
        },
        {
            "name": "atomdocs_validate",
            "description": (
                "Run deterministic full-pipeline validation (ingestion, schema, "
                "policy assertions, static analysis, and rendering dry-run) without writing artifacts."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Optional project path inside server root.",
                    },
                    "draft_id": {"type": "string"},
                    "channel_id": {"type": "string"},
                    "profile_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "openWorldHint": False},
        },
        {
            "name": "atomdocs_diagnostics",
            "description": (
                "Collect structured diagnostics across ingestion, data, policy assertions, "
                "and static analysis, including failed rules and remediation guidance."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Optional project path inside server root.",
                    },
                    "draft_id": {"type": "string"},
                    "channel_id": {"type": "string"},
                    "profile_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "include_passed_policies": {
                        "type": "boolean",
                        "description": "Include passing policy assertions in output (default: false).",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "openWorldHint": False},
        },
        {
            "name": "atomdocs_build",
            "description": (
                "Compile and publish an AtomDocs project to target artifacts "
                "(Markdown, DOCX, HTML, etc.) when all quality gates pass."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Optional project path inside server root.",
                    },
                    "draft_id": {"type": "string"},
                    "channel_id": {"type": "string"},
                    "profile_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "dry_run": {
                        "type": "boolean",
                        "description": "Validate and render in memory without writing artifact files.",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        },
        {
            "name": "atomdocs_read_source",
            "description": (
                "Read a UTF-8 text source file inside the project workspace and return "
                "its content together with its sha256 fingerprint for guarded patching."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "file": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Relative path to the source file inside the project.",
                    },
                    "path": {
                        "type": "string",
                        "description": "Optional project path inside server root.",
                    },
                },
                "required": ["file"],
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "openWorldHint": False},
        },
        {
            "name": "atomdocs_patch_source",
            "description": (
                "Safely patch or write a text source file inside the project with "
                "fingerprint guard, optional dry_run preview, and optional post-edit "
                "deterministic validation (with rollback_on_failure support)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "file": {
                        "type": "string",
                        "minLength": 1,
                        "description": "Relative path to the target file inside the project.",
                    },
                    "path": {
                        "type": "string",
                        "description": "Optional project path inside server root.",
                    },
                    "expected_fingerprint": {
                        "type": "string",
                        "description": "Required sha256 fingerprint from atomdocs_read_source when modifying an existing file.",
                    },
                    "replacements": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 50,
                        "description": "Exact text replacements to apply sequentially.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "old_text": {"type": "string", "minLength": 1},
                                "new_text": {"type": "string"},
                                "expected_count": {"type": "integer", "minimum": 1},
                            },
                            "required": ["old_text", "new_text"],
                            "additionalProperties": False,
                        },
                    },
                    "content": {
                        "type": "string",
                        "description": "Full replacement content (alternative to replacements; allowed for creating a new file when create_if_missing=true).",
                    },
                    "create_if_missing": {
                        "type": "boolean",
                        "description": "Allow creating a new file when content is provided (default: false).",
                    },
                    "dry_run": {
                        "type": "boolean",
                        "description": "Preview resulting fingerprint and line counts without writing to disk (default: false).",
                    },
                    "validate_after": {
                        "type": "boolean",
                        "description": "Run atomdocs validate immediately after writing (default: true).",
                    },
                    "rollback_on_failure": {
                        "type": "boolean",
                        "description": "Restore previous file contents if post-edit validation fails (default: false).",
                    },
                },
                "required": ["file"],
                "additionalProperties": False,
            },
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": False,
                "idempotentHint": False,
                "openWorldHint": False,
            },
        },
        {
            "name": "atomdocs_init_project",
            "description": (
                "Scaffold a complete runnable AtomDocs v2 project inside the server root "
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Target project directory relative to server root (created if missing).",
                    },
                    "template": {
                        "type": "string",
                        "enum": list(SUPPORTED_TEMPLATES),
                        "description": "Template to scaffold (default: minimal).",
                    },
                    "project_name": {
                        "type": "string",
                        "description": "Optional human-readable project name.",
                    },
                    "force": {
                        "type": "boolean",
                        "description": "Overwrite an existing AtomDocs project (default: false).",
                    },
                    "validate_after": {
                        "type": "boolean",
                        "description": "Run atomdocs validate right after scaffolding (default: true).",
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": False,
                "idempotentHint": False,
                "openWorldHint": False,
            },
        },
        {
            "name": "atomdocs_pack_bundle",
            "description": (
                "Validate, build, and package a production delivery bundle (.zip or directory) "
                "containing formal reports (DOCX/PDF/MD), spreadsheets (XLSX), supporting attachments, "
                "validation evidence, and a SHA-256 manifest."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "Optional project path inside server root.",
                    },
                    "bundle_id": {
                        "type": "string",
                        "description": "Optional named bundle ID declared in atomdocs.yaml.",
                    },
                    "draft_id": {
                        "type": "string",
                        "description": "Optional draft ID override.",
                    },
                    "channel_id": {
                        "type": "string",
                        "description": "Optional channel ID override.",
                    },
                    "profile_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional presentation profile IDs override.",
                    },
                    "output": {
                        "type": "string",
                        "description": "Optional project-relative output .zip or directory path.",
                    },
                    "format": {
                        "type": "string",
                        "enum": ["zip", "dir"],
                        "description": "Delivery bundle format ('zip' or 'dir').",
                    },
                    "attachments": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional extra project-relative files or directories to bundle.",
                    },
                    "include_evidence": {
                        "type": "boolean",
                        "description": "Whether to include validation-report.json and evidence summaries (default: true).",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        },
        {
            "name": "atomdocs_prepare_review",
            "description": (
                "Prepare an isolated review packet (current content fingerprint, chapter stats, "
                "deterministic gate warnings, conflict list, and review rubric) for an independent Reviewer Agent."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Optional project path inside server root."},
                    "draft_id": {"type": "string", "description": "Optional draft ID (defaults to entry draft)."},
                },
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "openWorldHint": False},
        },
        {
            "name": "atomdocs_record_review",
            "description": (
                "Validate and record a fingerprint-bound independent Agent Review verdict "
                "into data/review-verdict.json."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Optional project path inside server root."},
                    "verdict": {
                        "type": "object",
                        "description": "Structured ReviewVerdict JSON matching the AtomDocs review schema.",
                    },
                },
                "required": ["verdict"],
                "additionalProperties": False,
            },
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        },
        {
            "name": "atomdocs_review_status",
            "description": (
                "Check whether the current compiled draft has a valid, non-stale independent Agent Review signoff."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Optional project path inside server root."},
                    "draft_id": {"type": "string", "description": "Optional draft ID."},
                },
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "openWorldHint": False},
        },
        {
            "name": "atomdocs_review_comments",
            "description": (
                "Read human inline/block annotations from data/review-comments.json and pending conflict "
                "decisions from data/decisions.json so the Agent can address reviewer feedback."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Optional project path inside server root."},
                    "status": {
                        "type": "string",
                        "enum": ["all", "open", "resolved"],
                        "description": "Filter human comments by status (default: open).",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {"readOnlyHint": True, "openWorldHint": False},
        },
        {
            "name": "atomdocs_notify",
            "description": (
                "Build and optionally push a Feishu Interactive Card 2.0 summarizing deterministic "
                "validation gates, pending conflicts, human review comments, and direct Review UI links."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Optional project path inside server root."},
                    "channel": {
                        "type": "string",
                        "enum": list(SUPPORTED_CHANNELS),
                        "description": "Notification channel (default: feishu).",
                    },
                    "webhook_url": {
                        "type": "string",
                        "description": "Optional webhook URL (falls back to ATOMDOCS_FEISHU_WEBHOOK).",
                    },
                    "review_url": {
                        "type": "string",
                        "description": "Optional Review UI URL opened by the card's primary button.",
                    },
                    "repo_url": {
                        "type": "string",
                        "description": "Optional Git repository URL override.",
                    },
                    "draft_id": {"type": "string", "description": "Optional draft ID."},
                    "event": {
                        "type": "string",
                        "enum": ["build", "review_updated", "approved", "changes_requested"],
                        "description": "Card event type (default: build).",
                    },
                    "note": {"type": "string", "description": "Optional short note shown in the card."},
                    "dry_run": {
                        "type": "boolean",
                        "description": "Return rendered Card JSON without sending HTTP request (default: false).",
                    },
                },
                "additionalProperties": False,
            },
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": False,
                "idempotentHint": False,
                "openWorldHint": True,
            },
        },
    ]


def _serialize_class(cls: Class) -> dict[str, Any]:
    return {
        "id": cls.id,
        "label": cls.label,
        "fingerprint": cls.fingerprint,
        "fields": [
            {
                "id": field.id,
                "kind": field.kind,
                "annotation": field.annotation,
                "label": field.label,
                "relation_kind": field.relation_kind,
                "target_class": field.target_class,
                "derivation": field.derivation.as_dict() if field.derivation else None,
            }
            for field in cls.fields
        ],
    }


def _serialize_object(obj: Object, *, include_properties: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": obj.id,
        "class_id": obj.class_.id,
        "record_id": obj.record_id,
        "fingerprint": obj.fingerprint,
        "source_refs": list(obj.source_refs),
        "source_locators": list(obj.source_locators),
    }
    if include_properties:
        payload["properties"] = [prop.as_dict() for prop in obj.properties]
    return payload


def _as_diagnostic_dict(item: Any) -> dict[str, Any]:
    if hasattr(item, "diagnostic") and hasattr(item.diagnostic, "as_dict"):
        return item.diagnostic.as_dict()
    if hasattr(item, "as_dict"):
        return item.as_dict()
    return {"message": str(item)}


def _serialize_build_result(
    result: BuildResult,
    *,
    dry_run: bool,
    include_passed_policies: bool = False,
) -> dict[str, Any]:
    policy_diagnostics = [
        item.as_dict()
        for item in result.policy.diagnostics
        if include_passed_policies or not item.passed
    ]
    analysis_items = getattr(result.analysis, "diagnostics", ())
    return {
        "status": "succeeded",
        "dry_run": dry_run,
        "project": str(result.project.root),
        "selection": {
            "draft_id": result.selected_draft_id,
            "channel_id": result.selected_channel_id,
            "profile_ids": list(result.selected_profile_ids),
        },
        "summary": {
            "class_count": len(result.project.classes),
            "object_count": len(result.objects),
            "record_count": len(result.project.records),
            "policy_total": len(result.policy.diagnostics),
            "policy_failed": sum(
                1 for item in result.policy.diagnostics if not item.passed
            ),
            "analysis_diagnostics": len(analysis_items),
            "quality_passed": result.quality.passed,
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
        "diagnostics": {
            "ingestion": [
                _as_diagnostic_dict(item)
                for item in result.project.ingestion_diagnostics
            ],
            "data": [
                _as_diagnostic_dict(item) for item in result.project.data_diagnostics
            ],
            "policy": policy_diagnostics,
            "analysis": [_as_diagnostic_dict(item) for item in analysis_items],
        },
    }


def _diagnostic_payload(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, AtomDocsError):
        diagnostic = exc.diagnostic
    else:
        diagnostic = Diagnostic(
            code="ATOMDOCS-MCP-ERROR",
            category=type(exc).__name__,
            message=str(exc),
        )
    return {
        "status": "failed",
        "diagnostic": diagnostic.as_dict(),
        "findings": collect_findings(exc) if isinstance(exc, AtomDocsError) else [diagnostic.as_dict()],
    }


class AtomDocsMcpServer:
    """Standard JSON-RPC 2.0 MCP server scoped to a local AtomDocs root directory."""

    def __init__(self, root: Path) -> None:
        self.root = root.expanduser().resolve()

    def _resolve_project_dir(self, path_arg: Any = None) -> Path:
        if path_arg is None or str(path_arg).strip() == "":
            candidate = self.root
        else:
            raw = Path(str(path_arg))
            candidate = raw if raw.is_absolute() else (self.root / raw)
            candidate = candidate.resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise ValueError(
                f"Project path escapes server root ({self.root}): {candidate}"
            ) from exc
        if not candidate.is_dir():
            raise ValueError(f"Project directory does not exist: {candidate}")
        return candidate

    def _resolve_file_in_project(self, project_dir: Path, relative_file: str) -> Path:
        raw = Path(relative_file)
        if raw.is_absolute():
            raise ValueError(f"Source file path must be relative: {relative_file}")
        candidate = (project_dir / raw).resolve()
        try:
            candidate.relative_to(project_dir)
        except ValueError as exc:
            raise ValueError(
                f"Source file escapes project directory ({project_dir}): {relative_file}"
            ) from exc
        return candidate

    def _selection_from_args(self, arguments: dict[str, Any]) -> BuildSelection:
        profile_ids_raw = arguments.get("profile_ids") or []
        if not isinstance(profile_ids_raw, list):
            raise ValueError("profile_ids must be an array of strings")
        return BuildSelection(
            draft_id=arguments.get("draft_id"),
            channel_id=arguments.get("channel_id"),
            profile_ids=tuple(str(item) for item in profile_ids_raw),
        )

    def _run_quietly(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return fn(*args, **kwargs)

    def _load_project(self, project_dir: Path) -> LoadedProject:
        return self._run_quietly(load_project, project_dir)

    def _tool_project_info(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._resolve_project_dir(arguments.get("path"))
        loaded = self._load_project(project_dir)
        manifest = loaded.manifest
        drafts = getattr(manifest.content, "drafts", None) or {}
        return {
            "project": str(loaded.root),
            "name": loaded.root.name,
            "working_language": manifest.metadata.working_language,
            "domain": manifest.domain,
            "datasets": sorted(loaded.datasets.keys()),
            "classes": sorted(loaded.classes.keys()),
            "object_count": len(loaded.objects),
            "record_count": len(loaded.records),
            "drafts": sorted(drafts.keys()) if isinstance(drafts, dict) else [],
            "channels": sorted(manifest.channels.keys()) if manifest.channels else [],
            "bundles": sorted(manifest.bundles.keys()) if manifest.bundles else [],
            "profiles": (
                sorted(manifest.presentations.keys()) if manifest.presentations else []
            ),
            "exports": sorted(loaded.exports.keys()),
            "ingestion_diagnostics": len(loaded.ingestion_diagnostics),
            "data_diagnostics": len(loaded.data_diagnostics),
        }

    def _tool_list_classes(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._resolve_project_dir(arguments.get("path"))
        loaded = self._load_project(project_dir)
        return {
            "project": str(loaded.root),
            "classes": [
                _serialize_class(loaded.classes[class_id])
                for class_id in sorted(loaded.classes.keys())
            ],
        }

    def _tool_list_objects(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._resolve_project_dir(arguments.get("path"))
        loaded = self._load_project(project_dir)
        class_filter = arguments.get("class_id")
        include_properties = bool(arguments.get("include_properties", False))
        limit = int(arguments.get("limit", 100))
        if limit < 1 or limit > 500:
            raise ValueError("limit must be between 1 and 500")
        matched = [
            loaded.objects[obj_id]
            for obj_id in sorted(loaded.objects.keys())
            if not class_filter or loaded.objects[obj_id].class_.id == class_filter
        ]
        return {
            "project": str(loaded.root),
            "total_matched": len(matched),
            "returned": min(len(matched), limit),
            "objects": [
                _serialize_object(obj, include_properties=include_properties)
                for obj in matched[:limit]
            ],
        }

    def _tool_get_object(self, arguments: dict[str, Any]) -> dict[str, Any]:
        object_id = str(arguments.get("object_id") or "").strip()
        if not object_id:
            raise ValueError("object_id is required")
        project_dir = self._resolve_project_dir(arguments.get("path"))
        loaded = self._load_project(project_dir)
        obj = loaded.objects.get(object_id)
        if obj is None:
            raise ValueError(f"Object not found: {object_id}")
        derivations = [
            derivation.as_dict()
            for derivation in loaded.derivations.values()
            if derivation.result_object_id == object_id
        ]
        return {
            "project": str(loaded.root),
            "object": _serialize_object(obj, include_properties=True),
            "derivations": derivations,
        }

    def _tool_list_sources(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._resolve_project_dir(arguments.get("path"))
        loaded = self._load_project(project_dir)
        datasets_payload: list[dict[str, Any]] = []
        for dataset_id in sorted(loaded.datasets.keys()):
            dataset = loaded.datasets[dataset_id]
            sources_payload: list[dict[str, Any]] = []
            for source_id in sorted(dataset.sources.keys()):
                source = dataset.sources[source_id]
                source_path = getattr(source, "path", None)
                sources_payload.append(
                    {
                        "id": source_id,
                        "kind": getattr(source, "kind", type(source).__name__),
                        "path": str(source_path) if source_path is not None else None,
                        "exists": (
                            Path(source_path).exists()
                            if source_path is not None
                            else True
                        ),
                        "fingerprint": getattr(source, "fingerprint", None),
                    }
                )
            datasets_payload.append(
                {
                    "id": dataset_id,
                    "source_count": len(sources_payload),
                    "sources": sources_payload,
                }
            )
        return {
            "project": str(loaded.root),
            "datasets": datasets_payload,
        }

    def _tool_validate(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._resolve_project_dir(arguments.get("path"))
        selection = self._selection_from_args(arguments)
        try:
            result = self._run_quietly(validate, project_dir, selection=selection)
            return _serialize_build_result(result, dry_run=True)
        except (AtomDocsError, ValueError) as exc:
            return {
                "project": str(project_dir),
                "dry_run": True,
                **_diagnostic_payload(exc),
            }

    def _tool_diagnostics(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._resolve_project_dir(arguments.get("path"))
        selection = self._selection_from_args(arguments)
        include_passed = bool(arguments.get("include_passed_policies", False))
        try:
            result = self._run_quietly(validate, project_dir, selection=selection)
            serialized = _serialize_build_result(
                result,
                dry_run=True,
                include_passed_policies=include_passed,
            )
            return {
                "project": str(project_dir),
                "status": "succeeded",
                "summary": serialized["summary"],
                "diagnostics": serialized["diagnostics"],
            }
        except (AtomDocsError, ValueError) as exc:
            return {
                "project": str(project_dir),
                **_diagnostic_payload(exc),
            }

    def _tool_build(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._resolve_project_dir(arguments.get("path"))
        selection = self._selection_from_args(arguments)
        dry_run = bool(arguments.get("dry_run", False))
        try:
            fn = validate if dry_run else build
            result = self._run_quietly(fn, project_dir, selection=selection)
            return _serialize_build_result(result, dry_run=dry_run)
        except (AtomDocsError, ValueError) as exc:
            return {
                "project": str(project_dir),
                "dry_run": dry_run,
                **_diagnostic_payload(exc),
            }

    def _tool_read_source(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._resolve_project_dir(arguments.get("path"))
        rel_file = str(arguments.get("file") or "").strip()
        if not rel_file:
            raise ValueError("file is required")
        target = self._resolve_file_in_project(project_dir, rel_file)
        if not target.is_file():
            raise ValueError(f"Source file not found: {rel_file}")
        raw = target.read_bytes()
        if len(raw) > MAX_SOURCE_BYTES:
            raise ValueError(
                f"Source file exceeds {MAX_SOURCE_BYTES} bytes limit: {rel_file}"
            )
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"Source file is not valid UTF-8 text: {rel_file}") from exc
        return {
            "project": str(project_dir),
            "file": str(target.relative_to(project_dir)),
            "fingerprint": fingerprint_bytes(raw),
            "size_bytes": len(raw),
            "line_count": len(text.splitlines()),
            "content": text,
        }

    def _tool_patch_source(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._resolve_project_dir(arguments.get("path"))
        rel_file = str(arguments.get("file") or "").strip()
        if not rel_file:
            raise ValueError("file is required")
        target = self._resolve_file_in_project(project_dir, rel_file)
        replacements = arguments.get("replacements")
        new_content_arg = arguments.get("content")
        create_if_missing = bool(arguments.get("create_if_missing", False))
        dry_run = bool(arguments.get("dry_run", False))
        validate_after = bool(arguments.get("validate_after", True))
        rollback_on_failure = bool(arguments.get("rollback_on_failure", False))

        if (replacements is None) == (new_content_arg is None):
            raise ValueError("Provide exactly one of replacements or content")

        existed = target.is_file()
        previous_bytes: bytes | None = None
        if existed:
            previous_bytes = target.read_bytes()
            current_fp = fingerprint_bytes(previous_bytes)
            expected_fp = str(arguments.get("expected_fingerprint") or "").strip()
            if not expected_fp:
                raise ValueError(
                    "expected_fingerprint is required when modifying an existing file"
                )
            if expected_fp != current_fp:
                raise ValueError(
                    f"Fingerprint mismatch for {rel_file}: expected {expected_fp}, got {current_fp}"
                )
            current_text = previous_bytes.decode("utf-8")
            if replacements is not None:
                updated_text = current_text
                for idx, item in enumerate(replacements):
                    old_text = str(item["old_text"])
                    new_text = str(item["new_text"])
                    count = updated_text.count(old_text)
                    expected_count = item.get("expected_count")
                    if count == 0:
                        raise ValueError(
                            f"Replacement #{idx + 1} old_text not found in {rel_file}"
                        )
                    if expected_count is not None and count != int(expected_count):
                        raise ValueError(
                            f"Replacement #{idx + 1} matched {count} times, expected {expected_count}"
                        )
                    updated_text = updated_text.replace(old_text, new_text)
            else:
                updated_text = str(new_content_arg)
        else:
            if not create_if_missing or new_content_arg is None:
                raise ValueError(
                    f"Source file does not exist ({rel_file}); set create_if_missing=true with content to create it"
                )
            updated_text = str(new_content_arg)

        updated_bytes = updated_text.encode("utf-8")
        if len(updated_bytes) > MAX_SOURCE_BYTES:
            raise ValueError(f"Updated file exceeds {MAX_SOURCE_BYTES} bytes limit")
        new_fp = fingerprint_bytes(updated_bytes)

        response: dict[str, Any] = {
            "project": str(project_dir),
            "file": str(target.relative_to(project_dir)),
            "dry_run": dry_run,
            "created": not existed,
            "previous_fingerprint": (
                fingerprint_bytes(previous_bytes) if previous_bytes is not None else None
            ),
            "new_fingerprint": new_fp,
            "size_bytes": len(updated_bytes),
            "line_count": len(updated_text.splitlines()),
            "rolled_back": False,
        }
        if dry_run:
            return response

        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(updated_bytes)

        if validate_after:
            validation_payload = self._tool_validate({"path": str(project_dir)})
            response["validation"] = validation_payload
            if validation_payload.get("status") != "succeeded" and rollback_on_failure:
                if existed and previous_bytes is not None:
                    target.write_bytes(previous_bytes)
                else:
                    target.unlink(missing_ok=True)
                response["rolled_back"] = True
        return response

    def _tool_init_project(self, arguments: dict[str, Any]) -> dict[str, Any]:
        raw_path = str(arguments.get("path") or "").strip()
        if not raw_path:
            raise ValueError("path is required")
        cand = Path(raw_path)
        target_dir = cand.resolve() if cand.is_absolute() else (self.root / cand).resolve()
        try:
            target_dir.relative_to(self.root)
        except ValueError as exc:
            raise ValueError(
                f"Project path escapes server root ({self.root}): {target_dir}"
            ) from exc

        payload = init_project(
            target_dir,
            template=str(arguments.get("template") or "minimal"),
            project_name=(
                str(arguments["project_name"])
                if arguments.get("project_name")
                else None
            ),
            force=bool(arguments.get("force", False)),
        )
        if bool(arguments.get("validate_after", True)):
            payload["validation"] = self._tool_validate({"path": str(target_dir)})
        return payload

    def _tool_pack_bundle(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._resolve_project_dir(arguments.get("path"))
        raw_profiles = arguments.get("profile_ids")
        profile_ids = (
            tuple(str(item) for item in raw_profiles if str(item).strip())
            if isinstance(raw_profiles, list)
            else ()
        )
        raw_attachments = arguments.get("attachments")
        attachments = (
            tuple(str(item) for item in raw_attachments if str(item).strip())
            if isinstance(raw_attachments, list)
            else ()
        )
        selection = BuildSelection(
            draft_id=(str(arguments["draft_id"]).strip() if arguments.get("draft_id") else None),
            channel_id=(str(arguments["channel_id"]).strip() if arguments.get("channel_id") else None),
            profile_ids=profile_ids,
        )
        raw_output = arguments.get("output")
        output_arg: Path | None = None
        if isinstance(raw_output, str) and raw_output.strip():
            output_arg = self._resolve_file_in_project(project_dir, raw_output.strip())
        fmt = arguments.get("format")
        bundle_format = fmt if fmt in ("zip", "dir") else None
        include_evidence = (
            bool(arguments["include_evidence"])
            if "include_evidence" in arguments and arguments["include_evidence"] is not None
            else None
        )
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            result = pack_bundle(
                project_dir,
                bundle_id=(str(arguments["bundle_id"]).strip() if arguments.get("bundle_id") else None),
                output=output_arg,
                output_format=bundle_format,
                selection=selection,
                attachments=attachments,
                include_evidence=include_evidence,
            )
        return {"status": "succeeded", **result.as_dict()}

    def _tool_prepare_review(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._resolve_project_dir(arguments.get("path"))
        draft_id = str(arguments["draft_id"]).strip() if arguments.get("draft_id") else None
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            packet = prepare_review_packet(project_dir, draft_id=draft_id)
        return {"status": "succeeded", **packet}

    def _tool_record_review(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._resolve_project_dir(arguments.get("path"))
        verdict_raw = arguments.get("verdict")
        if not isinstance(verdict_raw, dict):
            raise ValueError("verdict must be a JSON object")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            verdict, target_path, fp = record_review_verdict(project_dir, verdict_raw)
        return {
            "status": "succeeded",
            "path": str(target_path),
            "fingerprint": fp,
            "verdict": verdict.model_dump(mode="json"),
        }

    def _tool_review_status(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._resolve_project_dir(arguments.get("path"))
        draft_id = str(arguments["draft_id"]).strip() if arguments.get("draft_id") else None
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            packet = prepare_review_packet(project_dir, draft_id=draft_id)
        comments = load_review_comments(project_dir)
        open_comments = [c.model_dump(mode="json") for c in comments if c.status == "open"]
        decisions = load_decisions(project_dir)
        pending_decisions = [d for d in decisions if str(d.get("status") or "").lower() != "resolved"]
        return {
            "status": "succeeded",
            **packet["current_review_status"],
            "human_comments_open": len(open_comments),
            "human_comments": open_comments,
            "pending_decisions_count": len(pending_decisions),
        }

    def _tool_review_comments(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._resolve_project_dir(arguments.get("path"))
        status_filter = str(arguments.get("status") or "open").strip().lower()
        comments = load_review_comments(project_dir)
        if status_filter in ("open", "resolved"):
            comments = [c for c in comments if c.status == status_filter]
        decisions = load_decisions(project_dir)
        pending_decisions = [d for d in decisions if str(d.get("status") or "").lower() != "resolved"]
        return {
            "status": "succeeded",
            "project": str(project_dir),
            "filter": status_filter,
            "count": len(comments),
            "comments": [c.model_dump(mode="json") for c in comments],
            "pending_decisions": pending_decisions,
        }

    def _tool_notify(self, arguments: dict[str, Any]) -> dict[str, Any]:
        project_dir = self._resolve_project_dir(arguments.get("path"))
        res = send_notification(
            project_dir,
            channel=str(arguments.get("channel") or "feishu"),
            webhook_url=arguments.get("webhook_url"),
            review_url=arguments.get("review_url"),
            repo_url=arguments.get("repo_url"),
            draft_id=arguments.get("draft_id"),
            event=str(arguments.get("event") or "build"),  # type: ignore[arg-type]
            note=arguments.get("note"),
            dry_run=bool(arguments.get("dry_run", False)),
        )
        return {"status": "succeeded", **res}

    def _call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        handlers = {
            "atomdocs_project_info": self._tool_project_info,
            "atomdocs_list_classes": self._tool_list_classes,
            "atomdocs_list_objects": self._tool_list_objects,
            "atomdocs_get_object": self._tool_get_object,
            "atomdocs_list_sources": self._tool_list_sources,
            "atomdocs_validate": self._tool_validate,
            "atomdocs_diagnostics": self._tool_diagnostics,
            "atomdocs_build": self._tool_build,
            "atomdocs_read_source": self._tool_read_source,
            "atomdocs_patch_source": self._tool_patch_source,
            "atomdocs_init_project": self._tool_init_project,
            "atomdocs_pack_bundle": self._tool_pack_bundle,
            "atomdocs_prepare_review": self._tool_prepare_review,
            "atomdocs_record_review": self._tool_record_review,
            "atomdocs_review_status": self._tool_review_status,
            "atomdocs_review_comments": self._tool_review_comments,
            "atomdocs_notify": self._tool_notify,
        }
        handler = handlers.get(name)
        if handler is None:
            raise KeyError(f"Unknown tool: {name}")
        return handler(arguments)

    def _list_resources(self) -> list[dict[str, Any]]:
        return [
            {
                "uri": "atomdocs://project/info",
                "name": "AtomDocs Project Info",
                "description": "Manifest metadata, datasets, drafts, channels, and profiles.",
                "mimeType": "application/json",
            },
            {
                "uri": "atomdocs://project/classes",
                "name": "AtomDocs Ontology Classes",
                "description": "Domain Pydantic schemas, fields, relations, and derivations.",
                "mimeType": "application/json",
            },
            {
                "uri": "atomdocs://project/diagnostics",
                "name": "AtomDocs Deterministic Diagnostics",
                "description": "Latest validation diagnostics across ingestion, data, policy, and analysis.",
                "mimeType": "application/json",
            },
        ]

    def _read_resource(self, uri: str) -> dict[str, Any]:
        if uri == "atomdocs://project/info":
            payload = self._tool_project_info({})
        elif uri == "atomdocs://project/classes":
            payload = self._tool_list_classes({})
        elif uri == "atomdocs://project/diagnostics":
            payload = self._tool_diagnostics({})
        else:
            raise ValueError(f"Unknown MCP resource URI: {uri}")
        return {
            "contents": [
                {
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": json.dumps(payload, ensure_ascii=False, indent=2),
                }
            ]
        }

    def handle_message(self, message: dict[str, Any]) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 MCP message and return a response or None for notifications."""
        method = str(message.get("method") or "")
        request_id = message.get("id")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}

        if request_id is None:
            return None

        try:
            if method == "initialize":
                requested = params.get("protocolVersion")
                negotiated = (
                    str(requested)
                    if isinstance(requested, str) and requested
                    else MCP_PROTOCOL_VERSION
                )
                result: Any = {
                    "protocolVersion": negotiated,
                    "capabilities": {"tools": {}, "resources": {}},
                    "serverInfo": {
                        "name": SERVER_NAME,
                        "title": "AtomDocs MCP Server",
                        "version": _server_version(),
                    },
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": _tool_definitions()}
            elif method == "tools/call":
                tool_name = str(params.get("name") or "")
                arguments = (
                    params.get("arguments")
                    if isinstance(params.get("arguments"), dict)
                    else {}
                )
                try:
                    payload = self._call_tool(tool_name, arguments)
                    result = {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(payload, ensure_ascii=False, indent=2),
                            }
                        ],
                        "structuredContent": payload,
                        "isError": False,
                    }
                except (AtomDocsError, ValueError, OSError) as tool_error:
                    err_payload = _diagnostic_payload(tool_error)
                    result = {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(err_payload, ensure_ascii=False),
                            }
                        ],
                        "structuredContent": err_payload,
                        "isError": True,
                    }
            elif method == "resources/list":
                result = {"resources": self._list_resources()}
            elif method == "resources/read":
                uri = str(params.get("uri") or "")
                result = self._read_resource(uri)
            elif method == "shutdown":
                result = {}
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            return {"jsonrpc": "2.0", "id": request_id, "result": result}
        except KeyError as error:
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32602, "message": str(error)},
            }
        except Exception as error:  # noqa: BLE001 - JSON-RPC protocol boundary
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32603, "message": str(error)},
            }


def generate_mcp_config(project_root: Path) -> dict[str, Any]:
    """Generate a standard .vscode/mcp.json server entry for an AtomDocs project."""
    resolved = project_root.expanduser().resolve()
    return {
        "servers": {
            "atomdocs": {
                "type": "stdio",
                "command": "atomdocs",
                "args": ["mcp", "-p", str(resolved)],
            }
        }
    }


def write_mcp_config(
    project_root: Path,
    config_path: Path | None = None,
    *,
    force: bool = False,
) -> Path:
    """Write a standard MCP configuration file without overwriting unless force=True."""
    resolved_root = project_root.expanduser().resolve()
    target = config_path or (resolved_root / ".vscode" / "mcp.json")
    if target.exists() and not force:
        raise FileExistsError(
            f"MCP config already exists: {target} (use --force to overwrite)"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(generate_mcp_config(resolved_root), ensure_ascii=False, indent=2)
        + "\n",
        encoding="utf-8",
    )
    return target


def serve_stdio(root: Path, source: BinaryIO, pipe: BinaryIO) -> int:
    server = AtomDocsMcpServer(root)
    for raw_line in source:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
            pipe.write((json.dumps(err, ensure_ascii=False) + "\n").encode("utf-8"))
            pipe.flush()
            continue
        if not isinstance(message, dict):
            continue
        response = server.handle_message(message)
        if response is not None:
            pipe.write(
                (json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8")
            )
            pipe.flush()
        if message.get("method") == "shutdown":
            break
    return 0


def run_stdio_mcp_server(root: Path | None = None) -> int:
    target = (root or Path(".")).expanduser().resolve()
    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as pipe:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        return serve_stdio(target, sys.stdin.buffer, pipe)
