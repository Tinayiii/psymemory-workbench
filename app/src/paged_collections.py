"""Opaque cursor pagination shared by long local workbench lists."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Iterable

def normalize_query(value: Any) -> str:
    return " ".join(str(value or "").strip().split()).casefold()


def timestamp_micros(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return 0
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.astimezone(timezone.utc).timestamp() * 1_000_000)


def collection_generation(
    store_id: str,
    collection: str,
    versions: Iterable[tuple[str, str]],
) -> str:
    return query_identity_digest({
        "store_id": store_id,
        "collection": collection,
        "versions": sorted(versions),
    })[:32]


def query_identity_digest(value: Any) -> str:
    encoded = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def encode_cursor(value: dict[str, Any]) -> str:
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(encoded).decode("ascii").rstrip("=")


def decode_cursor(value: str) -> dict[str, Any] | None:
    try:
        padded = value + "=" * (-len(value) % 4)
        decoded = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (ValueError, TypeError, UnicodeDecodeError):
        return None
    return decoded if isinstance(decoded, dict) else None
