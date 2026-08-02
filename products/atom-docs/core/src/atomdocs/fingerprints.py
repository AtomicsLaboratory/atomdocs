"""Stable content fingerprints shared by compiler layers."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def fingerprint_bytes(value: bytes) -> str:
    return f"sha256:{hashlib.sha256(value).hexdigest()}"


def fingerprint_text(value: str) -> str:
    return fingerprint_bytes(value.encode("utf-8"))


def fingerprint_value(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return fingerprint_bytes(payload)
