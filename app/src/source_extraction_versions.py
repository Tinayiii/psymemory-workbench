"""Version and currency contracts for source-derived extraction results."""

from __future__ import annotations

import hashlib
import json
from typing import Any
from uuid import uuid4

from .models import EventMemory


SOURCE_EXTRACTION_CONTRACT_VERSION = "source02-v2"


def source_input_payload(node: EventMemory) -> dict[str, Any]:
    """Return only fields that affect extraction input semantics."""

    text = str(node.summary or node.fact.what or "").strip()
    return {
        "title": str(node.title or "未命名片段"),
        "raw_ref": str(node.raw_ref or node.id),
        "source": node.source.value,
        "prompt_text": text,
    }


def source_input_fingerprint(node: EventMemory) -> str:
    return source_input_fingerprint_payload(node.model_dump(mode="json"))


def source_input_fingerprint_payload(payload: dict[str, Any]) -> str:
    """Hash serialized extraction inputs for repository-side currency checks."""

    fact = payload.get("fact") if isinstance(payload.get("fact"), dict) else {}
    text = str(payload.get("summary") or fact.get("what") or "").strip()
    fingerprint_payload = {
        "title": str(payload.get("title") or "未命名片段"),
        "raw_ref": str(payload.get("raw_ref") or payload.get("id") or ""),
        "source": str(payload.get("source") or "manual"),
        "prompt_text": text,
    }
    encoded = json.dumps(
        fingerprint_payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def source_extraction_state(
    node: EventMemory,
    head: dict[str, Any] | None,
) -> dict[str, Any]:
    fingerprint = source_input_fingerprint(node)
    return {
        "status": (
            "unextracted"
            if head is None
            else "extracted"
            if head["source_input_fingerprint"] == fingerprint
            else "pending_reextract"
        ),
        "head": head,
        "current_source_input_fingerprint": fingerprint,
    }


def new_source_extraction_version_id() -> str:
    return f"source-version-{uuid4()}"
