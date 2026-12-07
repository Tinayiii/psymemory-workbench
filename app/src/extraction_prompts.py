"""Prompt templates for structured extraction."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from .schema_catalog import compact_schema_catalog, schema_catalog_metadata

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RUNTIME_PROMPT_PATH = PROJECT_ROOT / "prompts" / "event_memory_extraction_v2.md"
EVENT_MEMORY_EXTRACTION_PROMPT_VERSION = "event_memory_extraction_v2.4"
SCHEMA_EVALUATION_POLICY_VERSION = "schema-objective-stressor-check-v1"


@lru_cache(maxsize=1)
def event_memory_extraction_prompt() -> str:
    """Return the single source template before runtime catalog expansion."""

    return RUNTIME_PROMPT_PATH.read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def event_memory_runtime_extraction_prompt() -> str:
    """Return the event extraction prompt with the reviewed schema vocabulary."""

    metadata = schema_catalog_metadata()
    return (
        RUNTIME_PROMPT_PATH.read_text(encoding="utf-8")
        .replace("{{SCHEMA_CATALOG_VERSION}}", str(metadata["version"]))
        .replace("{{SCHEMA_CATALOG_DIGEST}}", str(metadata["digest"]))
        .replace(
            "{{SCHEMA_EVALUATION_POLICY_VERSION}}",
            SCHEMA_EVALUATION_POLICY_VERSION,
        )
        .replace("{{COMPACT_SCHEMA_CATALOG}}", compact_schema_catalog())
    )


def extraction_contract_metadata() -> dict[str, str]:
    """Return versions persisted with model-produced contract evidence."""

    metadata = schema_catalog_metadata()
    return {
        "catalog_version": str(metadata["version"]),
        "catalog_digest": str(metadata["digest"]),
        "prompt_version": EVENT_MEMORY_EXTRACTION_PROMPT_VERSION,
        "policy_version": SCHEMA_EVALUATION_POLICY_VERSION,
    }
