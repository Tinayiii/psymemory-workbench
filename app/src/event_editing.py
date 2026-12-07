"""Strict event business-snapshot editing and revision restoration."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .application_contracts import ApiValidationError
from .domain_commands import DomainStateConflict
from .enums import (
    CopingStyle,
    EventStatus,
    ImportanceLevel,
    SchemaMode,
    SensitivityLevel,
    VerificationStatus,
)
from .models import (
    EmotionChain,
    EventMemory,
    EventRevision,
    SchemaApplicability,
    utc_now,
)
from .schema_catalog import schema_catalog_index


_REQUEST_FIELDS = {
    "user_id",
    "store_id",
    "command_id",
    "idempotency_key",
    "expected_revision",
    "expected_updated_at",
    "event",
}
_EVENT_FIELDS = {
    "title",
    "summary",
    "occurred_at",
    "occurred_at_action",
    "fact",
    "emotion_basic",
    "emotion_actual",
    "emotion_intensity",
    "body_sense",
    "thoughts",
    "behavior",
    "meaning",
    "emotion_chains",
    "emotion_chain",
    "importance",
    "sensitivity",
    "pattern_tags",
    "schema_summary",
}
_FACT_FIELDS = {"what", "result", "context", "trigger"}
_CHAIN_FIELDS = {"trigger", "thought", "emotion", "behavior", "outcome"}
_SCHEMA_SUMMARY_FIELDS = {
    "category",
    "schema_labels",
    "mode_labels",
    "coping_labels",
}
_SCHEMA_CATEGORIES = {
    "candidate_schema",
    "no_schema_signal",
    "objective_stressor",
    "adaptive_response",
    "positive_or_resource_event",
    "insufficient_evidence",
    "isolated_reaction",
}
_EDITABLE_STATUSES = {
    EventStatus.PENDING,
    EventStatus.NEEDS_REVIEW,
    EventStatus.ACTIVE,
    EventStatus.REVISED,
}


def event_revision_snapshot(
    event: EventMemory,
    *,
    identity_input_included: bool = False,
) -> EventRevision:
    """Capture every restorable business value before a user correction."""

    return EventRevision(
        snapshot_version=5,
        identity_input_included=identity_input_included,
        title=event.title,
        summary=event.summary,
        fact=event.fact,
        occurred_at=event.occurred_at,
        occurred_at_raw=event.occurred_at_raw,
        occurred_at_status=event.occurred_at_status,
        occurred_at_reason=event.occurred_at_reason,
        emotion_basic=list(event.emotion_basic),
        emotion_actual=list(event.emotion_actual),
        emotion_intensity=event.emotion_intensity,
        experience_mode=event.experience_mode,
        event_evidence_texts=list(event.event_evidence_texts),
        quoted_material=[item.model_copy() for item in event.quoted_material],
        body_sense=event.body_sense,
        thoughts=event.thoughts,
        behavior=event.behavior,
        meaning=event.meaning,
        meaning_review_status=event.meaning_review_status,
        emotion_chains=[chain.model_copy() for chain in event.emotion_chains],
        emotion_chain_reviews=dict(event.emotion_chain_reviews),
        schema_applicability=event.schema_applicability,
        schema_signals=[dict(item) for item in event.schema_signals],
        schema_candidate_evaluations=[
            dict(item) for item in event.schema_candidate_evaluations
        ],
        schema_evaluation_anomalies=[
            dict(item) for item in event.schema_evaluation_anomalies
        ],
        schema_mode_signals=[dict(item) for item in event.schema_mode_signals],
        pattern_tags=list(event.pattern_tags),
        importance=event.importance,
        sensitivity=event.sensitivity,
        confidence=event.confidence,
        person_mentions_payload=(
            [dict(item) for item in event.person_mentions_payload]
            if event.person_mentions_payload is not None
            else None
        ),
    )


def apply_complete_event_snapshot(
    event: EventMemory,
    payload: dict[str, Any],
    *,
    store_id: str,
) -> EventMemory:
    """Apply the v2 event snapshot without exposing system-owned fields."""

    if event.status not in _EDITABLE_STATUSES:
        raise DomainStateConflict("事件当前不可修改")
    _reject_unknown(payload, _REQUEST_FIELDS, "")
    requested_store = _required_string(payload.get("store_id"), "store_id", 160)
    if requested_store != store_id:
        raise DomainStateConflict("请求记忆库与当前应用范围不一致")
    raw_snapshot = payload.get("event")
    if not isinstance(raw_snapshot, dict):
        raise ApiValidationError("event必须是对象", field="event", code="invalid_type")
    snapshot = dict(raw_snapshot)
    _reject_unknown(snapshot, _EVENT_FIELDS, "event.")

    updates: dict[str, Any] = {}
    if "title" in snapshot:
        updates["title"] = _optional_text(snapshot.get("title"), "event.title", 120)
    if "summary" in snapshot:
        updates["summary"] = _required_string(
            snapshot.get("summary"), "event.summary", 4_000
        )

    _apply_date_update(event, snapshot, updates)
    if "fact" in snapshot:
        updates["fact"] = _event_fact(event, snapshot.get("fact"))
    for key in ("emotion_basic", "emotion_actual"):
        if key in snapshot:
            updates[key] = _string_list(snapshot.get(key), f"event.{key}", 20, 120)
    if "emotion_intensity" in snapshot:
        updates["emotion_intensity"] = _optional_intensity(
            snapshot.get("emotion_intensity")
        )
    for key in ("body_sense", "thoughts", "behavior", "meaning"):
        if key in snapshot:
            updates[key] = _optional_text(snapshot.get(key), f"event.{key}", 2_000)
    if "meaning" in snapshot and updates["meaning"] != event.meaning:
        updates["meaning_review_status"] = "confirmed" if updates["meaning"] else None
    if "emotion_chains" in snapshot:
        updates["emotion_chains"] = _emotion_chains(snapshot.get("emotion_chains"))
    elif "emotion_chain" in snapshot:
        legacy = _emotion_chain(snapshot.get("emotion_chain"), "event.emotion_chain")
        updates["emotion_chains"] = [legacy] if legacy is not None else []
    if "importance" in snapshot:
        updates["importance"] = _enum_value(
            ImportanceLevel,
            snapshot.get("importance"),
            "event.importance",
        )
    if "sensitivity" in snapshot:
        updates["sensitivity"] = _enum_value(
            SensitivityLevel,
            snapshot.get("sensitivity"),
            "event.sensitivity",
        )
    if "pattern_tags" in snapshot:
        updates["pattern_tags"] = _string_list(
            snapshot.get("pattern_tags"), "event.pattern_tags", 40, 120
        )
    if "schema_summary" in snapshot:
        updates.update(_schema_updates(event, snapshot.get("schema_summary")))

    revisions = [*event.revision_history, event_revision_snapshot(event)][-20:]
    updates.update(
        {
            "status": (
                EventStatus.ACTIVE
                if event.status in {EventStatus.PENDING, EventStatus.NEEDS_REVIEW}
                else EventStatus.REVISED
            ),
            "verification_status": VerificationStatus.USER_CORRECTED,
            "user_verified": True,
            "confidence": None,
            "review_reasons": [],
            "revision_history": revisions,
            "updated_at": utc_now(),
        }
    )
    return event.model_copy(update=updates)


def restore_event_revision(event: EventMemory, revision: EventRevision) -> EventMemory:
    """Restore a snapshot without inventing fields absent from older versions."""

    updates: dict[str, Any] = {
        "title": revision.title,
        "summary": revision.summary,
        "fact": revision.fact,
        "occurred_at": revision.occurred_at,
        "occurred_at_raw": revision.occurred_at_raw,
        "occurred_at_status": revision.occurred_at_status,
        "occurred_at_reason": revision.occurred_at_reason,
        "person_mentions_payload": revision.person_mentions_payload,
        "revision_history": event.revision_history[:-1],
        "updated_at": utc_now(),
    }
    if revision.snapshot_version >= 2:
        updates.update(
            {
                "emotion_basic": list(revision.emotion_basic),
                "emotion_actual": list(revision.emotion_actual),
                "emotion_intensity": revision.emotion_intensity,
                "body_sense": revision.body_sense,
                "thoughts": revision.thoughts,
                "behavior": revision.behavior,
                "meaning": revision.meaning,
                "emotion_chains": [
                    chain.model_copy() for chain in revision.emotion_chains
                ],
                "emotion_chain_reviews": dict(revision.emotion_chain_reviews),
                "schema_applicability": revision.schema_applicability,
                "schema_signals": [dict(item) for item in revision.schema_signals],
                "schema_candidate_evaluations": [
                    dict(item) for item in revision.schema_candidate_evaluations
                ],
                "schema_evaluation_anomalies": [
                    dict(item) for item in revision.schema_evaluation_anomalies
                ],
                "schema_mode_signals": [
                    dict(item) for item in revision.schema_mode_signals
                ],
                "pattern_tags": list(revision.pattern_tags),
                "importance": revision.importance,
                "sensitivity": revision.sensitivity,
                "confidence": revision.confidence,
            }
        )
    if revision.snapshot_version >= 3:
        updates.update(
            {
                "experience_mode": revision.experience_mode,
                "event_evidence_texts": list(revision.event_evidence_texts),
                "quoted_material": [
                    item.model_copy() for item in revision.quoted_material
                ],
            }
        )
    if revision.snapshot_version >= 5:
        updates["meaning_review_status"] = revision.meaning_review_status
    return event.model_copy(update=updates)


def _reject_unknown(payload: dict[str, Any], allowed: set[str], prefix: str) -> None:
    unknown = sorted(set(payload) - allowed)
    if unknown:
        field = f"{prefix}{unknown[0]}"
        raise ApiValidationError(
            f"{field}不是可编辑字段",
            field=field,
            code="unsupported_field",
        )


def _required_string(value: Any, field: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ApiValidationError(f"{field}不能为空", field=field, code="required")
    text = value.strip()
    if len(text) > maximum:
        raise ApiValidationError(
            f"{field}不能超过 {maximum} 个字符",
            field=field,
            code="max_length",
        )
    return text


def _optional_text(value: Any, field: str, maximum: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ApiValidationError(f"{field}必须是文本", field=field, code="invalid_type")
    text = value.strip()
    if len(text) > maximum:
        raise ApiValidationError(
            f"{field}不能超过 {maximum} 个字符",
            field=field,
            code="max_length",
        )
    return text or None


def _string_list(value: Any, field: str, maximum_items: int, maximum: int) -> list[str]:
    if not isinstance(value, list):
        raise ApiValidationError(f"{field}必须是列表", field=field, code="invalid_type")
    values: list[str] = []
    for raw in value:
        if not isinstance(raw, str):
            raise ApiValidationError(
                f"{field}只能包含文本", field=field, code="invalid_type"
            )
        text = raw.strip()
        if not text:
            continue
        if len(text) > maximum:
            raise ApiValidationError(
                f"{field}单项不能超过 {maximum} 个字符",
                field=field,
                code="max_length",
            )
        if text not in values:
            values.append(text)
    if len(values) > maximum_items:
        raise ApiValidationError(
            f"{field}不能超过 {maximum_items} 项",
            field=field,
            code="max_items",
        )
    return values


def _event_fact(event: EventMemory, value: Any):
    if not isinstance(value, dict):
        raise ApiValidationError(
            "event.fact必须是对象", field="event.fact", code="invalid_type"
        )
    payload = dict(value)
    _reject_unknown(payload, _FACT_FIELDS, "event.fact.")
    updates: dict[str, Any] = {}
    if "what" in payload:
        updates["what"] = _optional_text(
            payload.get("what"), "event.fact.what", 4_000
        ) or ""
    for key in ("result", "context", "trigger"):
        if key in payload:
            updates[key] = _optional_text(
                payload.get(key), f"event.fact.{key}", 1_000
            )
    return event.fact.model_copy(update=updates)


def _optional_intensity(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value not in range(1, 6):
        raise ApiValidationError(
            "event.emotion_intensity必须是1到5",
            field="event.emotion_intensity",
            code="unsupported_value",
        )
    return value


def _emotion_chain(value: Any, field: str) -> EmotionChain | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ApiValidationError(
            f"{field}必须是对象或null",
            field=field,
            code="invalid_type",
        )
    payload = dict(value)
    _reject_unknown(payload, _CHAIN_FIELDS, f"{field}.")
    normalized = {
        key: _optional_text(payload.get(key), f"{field}.{key}", 1_000)
        for key in _CHAIN_FIELDS
        if key in payload
    }
    chain = EmotionChain(**normalized)
    return chain if any(getattr(chain, key) for key in _CHAIN_FIELDS) else None


def _emotion_chains(value: Any) -> list[EmotionChain]:
    if not isinstance(value, list):
        raise ApiValidationError(
            "event.emotion_chains必须是列表",
            field="event.emotion_chains",
            code="invalid_type",
        )
    chains: list[EmotionChain] = []
    seen: set[tuple[str | None, ...]] = set()
    for index, raw in enumerate(value):
        chain = _emotion_chain(raw, f"event.emotion_chains.{index}")
        if chain is None:
            continue
        signature = tuple(getattr(chain, key) for key in _CHAIN_FIELDS)
        if signature in seen:
            continue
        seen.add(signature)
        chains.append(chain)
    return chains


def _enum_value(enum_type: Any, value: Any, field: str):
    try:
        return enum_type(value)
    except (TypeError, ValueError) as exc:
        raise ApiValidationError(
            f"{field}值不受支持", field=field, code="unsupported_value"
        ) from exc


def _apply_date_update(
    event: EventMemory,
    snapshot: dict[str, Any],
    updates: dict[str, Any],
) -> None:
    if "occurred_at" not in snapshot and "occurred_at_action" not in snapshot:
        return
    action = str(snapshot.get("occurred_at_action") or "set").strip()
    if action == "keep":
        return
    if action == "unknown":
        updates.update(
            {
                "occurred_at": None,
                "occurred_at_raw": None,
                "occurred_at_status": "missing",
                "occurred_at_reason": "用户将发生时间标记为未知",
            }
        )
        return
    if action != "set":
        raise ApiValidationError(
            "event.occurred_at_action值不受支持",
            field="event.occurred_at_action",
            code="unsupported_value",
        )
    raw = snapshot.get("occurred_at")
    if isinstance(raw, datetime):
        parsed = raw
        raw_text = raw.isoformat()
    elif isinstance(raw, str) and raw.strip():
        raw_text = raw.strip()
        try:
            parsed = datetime.fromisoformat(raw_text.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ApiValidationError(
                "日期格式无法确认", field="event.occurred_at", code="invalid_date"
            ) from exc
    else:
        raise ApiValidationError(
            "设置发生时间时必须提供日期",
            field="event.occurred_at",
            code="required",
        )
    updates.update(
        {
            "occurred_at": parsed,
            "occurred_at_raw": raw_text,
            "occurred_at_status": "valid",
            "occurred_at_reason": None,
        }
    )


def _schema_updates(event: EventMemory, value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ApiValidationError(
            "event.schema_summary必须是对象",
            field="event.schema_summary",
            code="invalid_type",
        )
    payload = dict(value)
    _reject_unknown(payload, _SCHEMA_SUMMARY_FIELDS, "event.schema_summary.")
    category = str(
        payload.get("category", event.schema_applicability.category)
    ).strip()
    if category not in _SCHEMA_CATEGORIES:
        raise ApiValidationError(
            "event.schema_summary.category值不受支持",
            field="event.schema_summary.category",
            code="unsupported_value",
        )
    schema_labels = (
        _string_list(
            payload.get("schema_labels"),
            "event.schema_summary.schema_labels",
            18,
            120,
        )
        if "schema_labels" in payload
        else [str(item.get("schema")) for item in event.schema_signals if item.get("schema")]
    )
    known_schemas = set(schema_catalog_index())
    unknown_schemas = [item for item in schema_labels if item not in known_schemas]
    if unknown_schemas:
        raise ApiValidationError(
            "包含不受支持的图式标签",
            field="event.schema_summary.schema_labels",
            code="unsupported_value",
        )
    mode_labels = (
        _enum_list(
            payload.get("mode_labels"),
            SchemaMode,
            "event.schema_summary.mode_labels",
        )
        if "mode_labels" in payload
        else [str(item.get("mode")) for item in event.schema_mode_signals if item.get("mode")]
    )
    coping_labels = (
        _enum_list(
            payload.get("coping_labels"),
            CopingStyle,
            "event.schema_summary.coping_labels",
        )
        if "coping_labels" in payload
        else [
            str(item.get("coping_style"))
            for item in event.schema_mode_signals
            if item.get("coping_style")
        ]
    )
    signal_count = max(len(mode_labels), len(coping_labels))
    mode_signals = [
        {
            "mode": mode_labels[index] if index < len(mode_labels) else SchemaMode.UNKNOWN.value,
            "coping_style": (
                coping_labels[index]
                if index < len(coping_labels)
                else CopingStyle.UNKNOWN.value
            ),
            "source": "user_corrected",
        }
        for index in range(signal_count)
    ]
    return {
        "schema_applicability": SchemaApplicability(category=category),
        "schema_signals": [
            {"schema": item, "source": "user_corrected"} for item in schema_labels
        ],
        "schema_mode_signals": mode_signals,
        "schema_candidate_evaluations": [],
        "schema_evaluation_anomalies": [],
    }


def _enum_list(value: Any, enum_type: Any, field: str) -> list[str]:
    values = _string_list(value, field, 20, 120)
    allowed = {item.value for item in enum_type}
    if any(item not in allowed for item in values):
        raise ApiValidationError(
            f"{field}包含不受支持的值", field=field, code="unsupported_value"
        )
    return values
