"""Stable, store-scoped pagination for pending insight review queues."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Callable

from .application_contracts import serialize_node
from .domain_commands import DomainCursorStaleConflict
from .enums import (
    DialogueInsightStatus,
    InsightPayloadKind,
    InsightReviewAction,
    MemoryType,
)
from .models import DialogueInsight, InsightReviewRecord
from .resource_candidates import project_resource_queue


REVIEW_QUEUE_STAGES = frozenset({"event", "resource", "pattern"})


def insight_review_stage(insight: DialogueInsight) -> str:
    metadata = insight.metadata if isinstance(insight.metadata, dict) else {}
    if (
        insight.payload_kind == InsightPayloadKind.RESOURCE
        and metadata.get("candidate_source") == "event_resource_candidates"
    ):
        return "resource"
    if insight.payload_kind in {
        InsightPayloadKind.PATTERN,
        InsightPayloadKind.EDGE,
        InsightPayloadKind.USER_PROFILE_FIELD,
    }:
        return "pattern"
    source_ids = {
        str(value)
        for value in [
            *insight.source_event_ids,
            *(metadata.get("evidence_event_ids") or []),
        ]
        if str(value or "").strip()
    }
    return "pattern" if len(source_ids) >= 2 else "event"


class ReviewQueueWorkflow:
    def __init__(
        self,
        repository: Any,
        *,
        item_serializer: Callable[[DialogueInsight], dict[str, Any]] = serialize_node,
    ) -> None:
        self.repository = repository
        self.item_serializer = item_serializer

    def read(
        self,
        user_id: str,
        *,
        stage: str,
        limit: int = 20,
        cursor: str | None = None,
        generation: str | None = None,
    ) -> dict[str, Any]:
        normalized_stage = str(stage or "").strip().lower()
        if normalized_stage not in REVIEW_QUEUE_STAGES:
            raise ValueError("stage 必须是 event、resource 或 pattern")
        pending = [
            item
            for item in project_resource_queue(self.repository, user_id)
            if isinstance(item, DialogueInsight)
            and item.status in {
                DialogueInsightStatus.PENDING,
                DialogueInsightStatus.EDITING,
            }
        ]
        reviews = self.repository.list_insight_reviews(user_id)
        latest_defers = _latest_valid_defers(pending, reviews)
        profile_payloads = {
            item.id: self.item_serializer(item)
            for item in pending
            if item.payload_kind == InsightPayloadKind.USER_PROFILE_FIELD
        }
        stage_counts = {name: 0 for name in REVIEW_QUEUE_STAGES}
        for insight in pending:
            stage_counts[insight_review_stage(insight)] += 1
        current_generation = _queue_generation(
            str(getattr(self.repository, "store_version_id", "default")),
            pending,
            latest_defers,
            projection_tokens={
                item_id: {
                    "candidate_status": payload.get("candidate_status"),
                    "changed_event_ids": payload.get("changed_event_ids", []),
                }
                for item_id, payload in profile_payloads.items()
            },
        )
        if generation and generation != current_generation:
            raise DomainCursorStaleConflict()

        stage_items = [
            item for item in pending if insight_review_stage(item) == normalized_stage
        ]
        stage_items.sort(key=lambda item: _queue_sort_key(item, latest_defers))
        total = len(stage_items)
        if cursor:
            decoded = _decode_cursor(cursor)
            if not decoded or any(
                (
                    decoded.get("store_id") != str(getattr(self.repository, "store_version_id", "default")),
                    decoded.get("stage") != normalized_stage,
                    decoded.get("generation") != current_generation,
                )
            ):
                raise DomainCursorStaleConflict()
            cursor_key = _cursor_sort_key(decoded)
            if cursor_key is None:
                raise DomainCursorStaleConflict()
            stage_items = [
                item
                for item in stage_items
                if _queue_sort_key(item, latest_defers) > cursor_key
            ]

        safe_limit = max(1, min(int(limit), 100))
        page = stage_items[:safe_limit]
        next_cursor = None
        if len(stage_items) > safe_limit and page:
            next_cursor = _encode_cursor(
                store_id=str(getattr(self.repository, "store_version_id", "default")),
                stage=normalized_stage,
                generation=current_generation,
                sort_key=_queue_sort_key(page[-1], latest_defers),
            )
        return {
            "items": [
                profile_payloads.get(item.id) or self.item_serializer(item)
                for item in page
            ],
            "total": total,
            "next_cursor": next_cursor,
            "generation": current_generation,
            "stage_counts": {
                "event": stage_counts["event"],
                "resource": stage_counts["resource"],
                "pattern": stage_counts["pattern"],
            },
            "store_id": str(getattr(self.repository, "store_version_id", "default")),
            "stage": normalized_stage,
            "limit": safe_limit,
        }


def _latest_valid_defers(
    insights: list[DialogueInsight],
    reviews: list[InsightReviewRecord],
) -> dict[str, InsightReviewRecord]:
    insight_by_id = {item.id: item for item in insights}
    result: dict[str, InsightReviewRecord] = {}
    for review in reviews:
        insight = insight_by_id.get(review.insight_id)
        if insight is None or review.action != InsightReviewAction.DEFER:
            continue
        snapshot_updated_at = _parse_timestamp(review.insight_snapshot.get("updated_at"))
        if snapshot_updated_at is None or snapshot_updated_at != _as_utc(
            insight.updated_at
        ):
            continue
        existing = result.get(review.insight_id)
        if existing is None or (
            _as_utc(review.created_at), review.id
        ) > (
            _as_utc(existing.created_at), existing.id
        ):
            result[review.insight_id] = review
    return result


def _queue_sort_key(
    insight: DialogueInsight,
    latest_defers: dict[str, InsightReviewRecord],
) -> tuple[int, int, str]:
    deferred = latest_defers.get(insight.id)
    if deferred is not None:
        return (1, _timestamp_micros(deferred.created_at), insight.id)
    return (0, -_timestamp_micros(insight.updated_at), insight.id)


def _queue_generation(
    store_id: str,
    insights: list[DialogueInsight],
    latest_defers: dict[str, InsightReviewRecord],
    *,
    projection_tokens: dict[str, dict[str, Any]] | None = None,
) -> str:
    projection_tokens = projection_tokens or {}
    payload = [
        {
            "id": item.id,
            "stage": insight_review_stage(item),
            "status": item.status.value,
            "updated_at": item.updated_at.isoformat(),
            "resource_group_token": item.metadata.get("resource_group_token"),
            "defer_id": latest_defers[item.id].id if item.id in latest_defers else None,
            "deferred_at": (
                latest_defers[item.id].created_at.isoformat()
                if item.id in latest_defers
                else None
            ),
            "projection": projection_tokens.get(item.id),
        }
        for item in sorted(insights, key=lambda value: value.id)
    ]
    encoded = json.dumps(
        {"store_id": store_id, "items": payload},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:32]


def _encode_cursor(
    *,
    store_id: str,
    stage: str,
    generation: str,
    sort_key: tuple[int, int, str],
) -> str:
    payload = json.dumps(
        {
            "store_id": store_id,
            "stage": stage,
            "generation": generation,
            "sort_key": list(sort_key),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_cursor(value: str) -> dict[str, Any] | None:
    try:
        padded = value + "=" * (-len(value) % 4)
        decoded = json.loads(
            base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        )
    except (ValueError, TypeError, UnicodeDecodeError):
        return None
    return decoded if isinstance(decoded, dict) else None


def _cursor_sort_key(value: dict[str, Any]) -> tuple[int, int, str] | None:
    raw = value.get("sort_key")
    if not isinstance(raw, list) or len(raw) != 3:
        return None
    try:
        return (int(raw[0]), int(raw[1]), str(raw[2]))
    except (TypeError, ValueError):
        return None


def _timestamp_micros(value: datetime) -> int:
    return int(_as_utc(value).timestamp() * 1_000_000)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _parse_timestamp(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return _as_utc(parsed)
