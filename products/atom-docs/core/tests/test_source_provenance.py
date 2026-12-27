from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from atomdocs.contracts import FileSourceProvenanceSpec, ProjectManifest
from atomdocs.errors import ProjectError
from atomdocs.fingerprints import fingerprint_bytes
from atomdocs.plugins import load_domain
from atomdocs.project import _load_datasets


ROOT = Path(__file__).resolve().parents[4]
EXAMPLE = ROOT / "fixtures" / "compiler-project"


def actor() -> dict[str, str]:
    return {"label": "宋涤非", "identity_basis": "local-profile"}


def test_source_provenance_requires_one_ordered_revision_chain() -> None:
    first = "sha256:" + "1" * 64
    second = "sha256:" + "2" * 64
    document = {
        "origin": {
            "kind": "copied",
            "locator": "meeting-notes.md",
            "fingerprint": first,
            "recorded_at": "2026-08-05T12:00:00+08:00",
            "actor": actor(),
        },
        "revisions": [
            {
                "fingerprint": first,
                "parent_fingerprint": None,
                "recorded_at": "2026-08-05T12:00:00+08:00",
                "actor": actor(),
                "channel": "studio-import",
            },
            {
                "fingerprint": second,
                "parent_fingerprint": first,
                "recorded_at": "2026-08-05T12:30:00+08:00",
                "actor": actor(),
                "channel": "studio-editor",
            },
        ],
    }

    assert FileSourceProvenanceSpec.model_validate(document).revisions[-1].fingerprint == second
    document["revisions"][1]["parent_fingerprint"] = None
    with pytest.raises(ValidationError, match="ordered fingerprint chain"):
        FileSourceProvenanceSpec.model_validate(document)


def test_project_rejects_a_file_that_bypasses_its_latest_revision(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    shutil.copytree(EXAMPLE, project)
    source_path = project / "data" / "meeting-notes.md"
    source_path.write_text("# 原始纪要\n", encoding="utf-8")
    fingerprint = fingerprint_bytes(source_path.read_bytes())
    manifest_path = project / "atomdocs.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["datasets"] = {
        "notes": {
            "sources": {
                "meeting-notes": {
                    "kind": "file",
                    "path": "data/meeting-notes.md",
                    "media_type": "text/markdown",
                    "provenance": {
                        "origin": {
                            "kind": "authored",
                            "recorded_at": "2026-08-05T12:00:00+08:00",
                            "actor": actor(),
                        },
                        "revisions": [
                            {
                                "fingerprint": fingerprint,
                                "parent_fingerprint": None,
                                "recorded_at": "2026-08-05T12:00:00+08:00",
                                "actor": actor(),
                                "channel": "studio-create",
                            }
                        ],
                    },
                }
            }
        }
    }
    manifest_path.write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    parsed = ProjectManifest.model_validate(manifest)
    plugin = load_domain(parsed.domain, project)
    loaded = _load_datasets(project, parsed, plugin)
    assert loaded["notes"].sources[0].metadata.provenance["origin"]["kind"] == "authored"

    source_path.write_text("# 外部改写\n", encoding="utf-8")
    with pytest.raises(ProjectError, match="latest declared revision"):
        _load_datasets(project, parsed, plugin)
