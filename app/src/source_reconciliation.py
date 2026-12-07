"""Deterministic source re-extraction matching and three-way event merge.

The model produces new event candidates only. Stable database identities are
chosen locally, and only when the previous model baseline and the new
candidate form one strong, mutual, unambiguous pair.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field as dataclass_field
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Any, Iterable

from .enums import (
    EventStatus,
    PersonMentionResolutionStatus,
    PersonMentionType,
    VerificationStatus,
)
from .event_editing import event_revision_snapshot
from .models import EmotionChain, EventMemory, PersonMention, utc_now
from .person_identity import mentions_from_event_payload, prepare_identity_event


EVENT_MODEL_SNAPSHOT_VERSION = "source02-event-model-v3"
_LEGACY_EVENT_MODEL_SNAPSHOT_VERSIONS = frozenset(
    {"source02-event-model-v1", "source02-event-model-v2"}
)
MATCH_POLICY_VERSION = "source02-match-v1"
_MATCH_THRESHOLD = 0.58
_PLAUSIBLE_THRESHOLD = 0.28
_UNIQUE_MARGIN = 0.12

_MERGE_FIELDS = (
    "title",
    "summary",
    "date",
    "fact.who",
    "fact.what",
    "fact.result",
    "fact.context",
    "fact.trigger",
    "emotion_basic",
    "emotion_actual",
    "emotion_intensity",
    "experience_mode",
    "event_evidence_texts",
    "quoted_material",
    "body_sense",
    "thoughts",
    "behavior",
    "meaning",
    "emotion_chains",
    "schema_applicability",
    "schema_signals",
    "schema_mode_signals",
    "pattern_tags",
    "importance",
    "sensitivity",
    "person_mentions_payload",
)
_MATERIAL_FIELDS = frozenset(_MERGE_FIELDS)
_SYSTEM_REFRESH_FIELDS = (
    "confidence",
    "schema_candidate_evaluations",
    "schema_evaluation_anomalies",
)
_PROVENANCE_COMPAT_DEFAULTS = {
    "experience_mode": "literal_event",
    "event_evidence_texts": [],
    "quoted_material": [],
}
_EXPLICIT_MENTION_STATES = frozenset(
    {
        PersonMentionResolutionStatus.CONFIRMED_LINK,
        PersonMentionResolutionStatus.CONFIRMED_NEW,
        PersonMentionResolutionStatus.SUPPRESSED,
        PersonMentionResolutionStatus.REJECTED,
    }
)


@dataclass(frozen=True, slots=True)
class PreviousExtractionResult:
    event: EventMemory
    model_snapshot: dict[str, Any]
    resolution: str
    match_evidence: dict[str, Any]
    mentions: tuple[PersonMention, ...] = ()
    corrected_at: datetime | None = None
    corrected_at_by_field: dict[str, datetime] = dataclass_field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class IncomingExtractionCandidate:
    event: EventMemory
    model_snapshot: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ReconciledExtractionResult:
    event: EventMemory
    model_snapshot: dict[str, Any]
    resolution: str
    predecessor_event_ids: tuple[str, ...]
    match_evidence: dict[str, Any]
    mentions: tuple[PersonMention, ...]


@dataclass(frozen=True, slots=True)
class SourceReconciliationPlan:
    results: tuple[ReconciledExtractionResult, ...]
    superseded_event_ids: tuple[str, ...]
    ambiguous_history_event_ids: tuple[str, ...]
    summary: dict[str, int]


@dataclass(frozen=True, slots=True)
class _Snapshot:
    values: dict[str, Any]
    known_fields: frozenset[str]


@dataclass(frozen=True, slots=True)
class _PairScore:
    old_index: int
    new_index: int
    score: float
    signals: dict[str, float]

    @property
    def signal_count(self) -> int:
        return sum(1 for value in self.signals.values() if value > 0)

    @property
    def has_structural_signal(self) -> bool:
        return any(
            self.signals.get(name, 0.0) > 0
            for name in ("date", "context", "labels")
        )

    @property
    def strong(self) -> bool:
        return (
            self.score >= _MATCH_THRESHOLD
            and self.signal_count >= 2
            and self.has_structural_signal
        )

    @property
    def plausible(self) -> bool:
        return self.score >= _PLAUSIBLE_THRESHOLD and (
            self.signals.get("core_text", 0.0) > 0
            or self.signals.get("date", 0.0) > 0
        )


def event_model_snapshot(event: EventMemory) -> dict[str, Any]:
    """Persist the normalized extraction baseline used by later reconciliation."""

    data = event.model_dump(mode="json")
    return {
        "snapshot_contract": EVENT_MODEL_SNAPSHOT_VERSION,
        "title": data.get("title"),
        "summary": data.get("summary"),
        "date": {
            "occurred_at": data.get("occurred_at"),
            "occurred_at_raw": data.get("occurred_at_raw"),
            "occurred_at_status": data.get("occurred_at_status"),
            "occurred_at_reason": data.get("occurred_at_reason"),
        },
        "fact": dict(data.get("fact") or {}),
        "emotion_basic": list(data.get("emotion_basic") or []),
        "emotion_actual": list(data.get("emotion_actual") or []),
        "emotion_intensity": data.get("emotion_intensity"),
        "experience_mode": data.get("experience_mode"),
        "event_evidence_texts": list(data.get("event_evidence_texts") or []),
        "quoted_material": list(data.get("quoted_material") or []),
        "body_sense": data.get("body_sense"),
        "thoughts": data.get("thoughts"),
        "behavior": data.get("behavior"),
        "meaning": data.get("meaning"),
        "emotion_chains": list(data.get("emotion_chains") or []),
        "schema_applicability": dict(data.get("schema_applicability") or {}),
        "schema_signals": list(data.get("schema_signals") or []),
        "schema_candidate_evaluations": list(
            data.get("schema_candidate_evaluations") or []
        ),
        "schema_evaluation_anomalies": list(
            data.get("schema_evaluation_anomalies") or []
        ),
        "schema_mode_signals": list(data.get("schema_mode_signals") or []),
        "pattern_tags": list(data.get("pattern_tags") or []),
        "importance": data.get("importance"),
        "sensitivity": data.get("sensitivity"),
        "confidence": data.get("confidence"),
        "person_mentions_payload": list(data.get("person_mentions_payload") or []),
    }


def event_business_changed_fields(
    before_payload: dict[str, Any],
    after_payload: dict[str, Any],
    fallback: EventMemory,
) -> tuple[str, ...]:
    """Return user-editable event fields changed by one recorded command."""

    before_event = _event_payload(before_payload)
    after_event = _event_payload(after_payload)
    before = _snapshot_from_payload(before_event, fallback)
    after = _snapshot_from_payload(after_event, fallback)
    comparable = before.known_fields.intersection(after.known_fields)
    return tuple(
        sorted(
            field
            for field in comparable
            if before.values[field] != after.values[field]
        )
    )


def reconcile_source_events(
    previous_results: list[PreviousExtractionResult],
    incoming_results: list[IncomingExtractionCandidate],
    *,
    source_changed_at: datetime,
    now: datetime | None = None,
) -> SourceReconciliationPlan:
    """Match and merge one source's old and new extraction result sets."""

    applied_at = now or utc_now()
    pair_scores = [
        _score_pair(old_index, new_index, old, incoming)
        for old_index, old in enumerate(previous_results)
        for new_index, incoming in enumerate(incoming_results)
    ]
    plausible_by_old = _pairs_by_index(pair_scores, key="old", plausible_only=True)
    plausible_by_new = _pairs_by_index(pair_scores, key="new", plausible_only=True)
    all_by_old = _pairs_by_index(pair_scores, key="old", plausible_only=False)
    all_by_new = _pairs_by_index(pair_scores, key="new", plausible_only=False)

    matches: dict[int, _PairScore] = {}
    for pair in pair_scores:
        if not pair.strong:
            continue
        old_ranked = all_by_old.get(pair.old_index, [])
        new_ranked = all_by_new.get(pair.new_index, [])
        if not old_ranked or not new_ranked:
            continue
        if old_ranked[0] != pair or new_ranked[0] != pair:
            continue
        if not _has_unique_margin(old_ranked) or not _has_unique_margin(new_ranked):
            continue
        if len(plausible_by_old.get(pair.old_index, ())) != 1:
            continue
        if len(plausible_by_new.get(pair.new_index, ())) != 1:
            continue
        matches[pair.new_index] = pair

    results: list[ReconciledExtractionResult] = []
    matched_old_ids: set[str] = set()
    ambiguous_old_ids: set[str] = set()
    counts = {
        "unchanged": 0,
        "updated": 0,
        "new": 0,
        "pending_review": 0,
        "superseded": 0,
        "ambiguous": 0,
    }
    for new_index, incoming in enumerate(incoming_results):
        match = matches.get(new_index)
        if match is not None:
            previous = previous_results[match.old_index]
            merged, merge_evidence = _merge_matched_event(
                previous,
                incoming,
                source_changed_at=source_changed_at,
                now=applied_at,
            )
            mentions = _reconcile_mentions(previous.mentions, merged, now=applied_at)
            evidence = {
                "classification": "matched_1_to_1",
                "match_policy": _match_policy_evidence(),
                "score": round(match.score, 6),
                "signals": {
                    key: round(value, 6) for key, value in match.signals.items()
                },
                "signal_count": match.signal_count,
                **merge_evidence,
            }
            results.append(
                ReconciledExtractionResult(
                    event=merged,
                    model_snapshot=event_model_snapshot(incoming.event),
                    resolution="matched_1_to_1",
                    predecessor_event_ids=(previous.event.id,),
                    match_evidence=evidence,
                    mentions=mentions,
                )
            )
            matched_old_ids.add(previous.event.id)
            user_visible_change = bool(
                merge_evidence.get("changed_fields")
                or merge_evidence.get("review_required")
            )
            counts["updated" if user_visible_change else "unchanged"] += 1
            if merged.status == EventStatus.NEEDS_REVIEW:
                counts["pending_review"] += 1
            continue

        predecessors = tuple(
            previous_results[pair.old_index].event.id
            for pair in plausible_by_new.get(new_index, ())
        )
        classification = _ambiguity_classification(
            new_index,
            plausible_by_new=plausible_by_new,
            plausible_by_old=plausible_by_old,
        )
        event = incoming.event
        if classification != "new":
            ambiguous_old_ids.update(predecessors)
            counts["ambiguous"] += 1
            event = event.model_copy(
                update={
                    "status": EventStatus.NEEDS_REVIEW,
                    "verification_status": VerificationStatus.UNREVIEWED,
                    "review_reasons": list(
                        dict.fromkeys(
                            [*event.review_reasons, "source_reextract_ambiguous"]
                        )
                    ),
                    "updated_at": applied_at,
                }
            )
            resolution = "ambiguous_new"
        else:
            counts["new"] += 1
            event = event.model_copy(
                update={
                    "status": (
                        EventStatus.NEEDS_REVIEW
                        if event.status == EventStatus.NEEDS_REVIEW
                        else EventStatus.PENDING
                    ),
                    "verification_status": VerificationStatus.UNREVIEWED,
                }
            )
            resolution = "created"
        event = prepare_identity_event(event, event.person_mentions_payload)
        candidate_pairs = plausible_by_new.get(new_index, ())
        results.append(
            ReconciledExtractionResult(
                event=event,
                model_snapshot=event_model_snapshot(incoming.event),
                resolution=resolution,
                predecessor_event_ids=predecessors,
                match_evidence={
                    "classification": classification,
                    "match_policy": _match_policy_evidence(),
                    "candidate_scores": [
                        {
                            "event_id": previous_results[pair.old_index].event.id,
                            "score": round(pair.score, 6),
                            "signals": {
                                key: round(value, 6)
                                for key, value in pair.signals.items()
                            },
                        }
                        for pair in candidate_pairs
                    ],
                },
                mentions=tuple(
                    mentions_from_event_payload(
                        user_id=event.user_id,
                        event=event,
                        raw_mentions=event.person_mentions_payload,
                        source="source_reextract",
                    )
                ),
            )
        )
        if event.status == EventStatus.NEEDS_REVIEW:
            counts["pending_review"] += 1

    superseded_ids = tuple(
        previous.event.id
        for previous in previous_results
        if previous.event.id not in matched_old_ids
        and previous.event.id not in ambiguous_old_ids
    )
    counts["superseded"] = len(superseded_ids)
    return SourceReconciliationPlan(
        results=tuple(results),
        superseded_event_ids=superseded_ids,
        ambiguous_history_event_ids=tuple(
            previous.event.id
            for previous in previous_results
            if previous.event.id in ambiguous_old_ids
        ),
        summary=counts,
    )


def _score_pair(
    old_index: int,
    new_index: int,
    previous: PreviousExtractionResult,
    incoming: IncomingExtractionCandidate,
) -> _PairScore:
    old = _matching_view(previous.model_snapshot, previous.event)
    new = _matching_view(incoming.model_snapshot, incoming.event)
    date = 1.0 if old["dates"] and old["dates"].intersection(new["dates"]) else 0.0
    core = _text_similarity(old["core_text"], new["core_text"])
    context = _text_similarity(old["context_text"], new["context_text"])
    mentions = _set_similarity(old["mentions"], new["mentions"])
    labels = _set_similarity(old["labels"], new["labels"])
    signals = {
        "date": date,
        "core_text": core if core >= 0.42 else 0.0,
        "context": context if context >= 0.42 else 0.0,
        "mentions": mentions if mentions >= 0.5 else 0.0,
        "labels": labels if labels >= 0.5 else 0.0,
    }
    score = (
        0.34 * date
        + 0.36 * core
        + 0.14 * context
        + 0.10 * mentions
        + 0.06 * labels
    )
    return _PairScore(
        old_index=old_index,
        new_index=new_index,
        score=score,
        signals=signals,
    )


def _pairs_by_index(
    pairs: Iterable[_PairScore],
    *,
    key: str,
    plausible_only: bool,
) -> dict[int, list[_PairScore]]:
    grouped: dict[int, list[_PairScore]] = {}
    for pair in pairs:
        if plausible_only and not pair.plausible:
            continue
        index = pair.old_index if key == "old" else pair.new_index
        grouped.setdefault(index, []).append(pair)
    for values in grouped.values():
        values.sort(key=lambda item: (-item.score, item.old_index, item.new_index))
    return grouped


def _has_unique_margin(ranked: list[_PairScore]) -> bool:
    if len(ranked) <= 1:
        return True
    return ranked[0].score - ranked[1].score >= _UNIQUE_MARGIN


def _ambiguity_classification(
    new_index: int,
    *,
    plausible_by_new: dict[int, list[_PairScore]],
    plausible_by_old: dict[int, list[_PairScore]],
) -> str:
    predecessors = plausible_by_new.get(new_index, [])
    if not predecessors:
        return "new"
    merge = len(predecessors) > 1
    split = any(
        len(plausible_by_old.get(pair.old_index, ())) > 1 for pair in predecessors
    )
    if merge and split:
        return "complex_ambiguous"
    if merge:
        return "merge_ambiguous"
    if split:
        return "split_ambiguous"
    return "low_confidence"


def _merge_matched_event(
    previous: PreviousExtractionResult,
    incoming: IncomingExtractionCandidate,
    *,
    source_changed_at: datetime,
    now: datetime,
) -> tuple[EventMemory, dict[str, Any]]:
    current = previous.event
    current_snapshot = _snapshot_from_event(current)
    incoming_snapshot = _snapshot_from_event(incoming.event)
    baseline = _snapshot_from_payload(previous.model_snapshot, current)
    if previous.resolution == "legacy_correction_unknown":
        baseline = _Snapshot(values=current_snapshot.values, known_fields=frozenset())

    final_values: dict[str, Any] = {}
    changed_fields: list[str] = []
    model_changed_fields: list[str] = []
    conflict_fields: list[str] = []
    legacy_unknown_fields: list[str] = []
    legacy_baseline_unknown = previous.resolution == "legacy_correction_unknown"

    for field in _MERGE_FIELDS:
        current_value = current_snapshot.values[field]
        incoming_value = incoming_snapshot.values[field]
        if field not in baseline.known_fields:
            final_value = (
                incoming_value
                if field in _PROVENANCE_COMPAT_DEFAULTS
                and current_value == _PROVENANCE_COMPAT_DEFAULTS[field]
                else current_value
            )
            if current_value != incoming_value:
                legacy_unknown_fields.append(field)
        else:
            base_value = baseline.values[field]
            if current_value == base_value:
                final_value = incoming_value
            elif incoming_value == base_value or current_value == incoming_value:
                final_value = current_value
            else:
                conflict_fields.append(field)
                corrected_at = previous.corrected_at_by_field.get(
                    field,
                    previous.corrected_at,
                )
                user_is_later = _is_later(corrected_at, source_changed_at)
                source_is_later = _is_later(source_changed_at, corrected_at)
                final_value = (
                    incoming_value
                    if source_is_later and not user_is_later
                    else current_value
                )
            if incoming_value != base_value and field in _MATERIAL_FIELDS:
                model_changed_fields.append(field)
        final_values[field] = final_value
        if final_value != current_value:
            changed_fields.append(field)

    material_final_changes = [
        field for field in changed_fields if field in _MATERIAL_FIELDS
    ]
    needs_review = bool(
        material_final_changes
        or conflict_fields
        or legacy_unknown_fields
        or legacy_baseline_unknown
    )
    next_status = EventStatus.NEEDS_REVIEW if needs_review else current.status
    retained_user_value = any(
        final_values[field] == current_snapshot.values[field]
        and current_snapshot.values[field] != incoming_snapshot.values[field]
        for field in _MATERIAL_FIELDS
    )
    next_verification = current.verification_status
    if needs_review and not retained_user_value and not legacy_baseline_unknown:
        next_verification = VerificationStatus.UNREVIEWED

    review_reasons = list(current.review_reasons)
    if material_final_changes:
        review_reasons.append("source_reextract_changed")
    if conflict_fields:
        review_reasons.append("source_reextract_user_conflict")
    if legacy_unknown_fields:
        review_reasons.append("source_reextract_legacy_field_unknown")
    if legacy_baseline_unknown:
        review_reasons.append("source_reextract_legacy_baseline_unknown")
    review_reasons = list(dict.fromkeys(review_reasons))

    current_data = current.model_dump(mode="json")
    incoming_data = incoming.event.model_dump(mode="json")
    system_refreshed_fields = [
        field
        for field in _SYSTEM_REFRESH_FIELDS
        if current_data.get(field) != incoming_data.get(field)
    ]

    business_state_changed = (
        bool(changed_fields)
        or next_status != current.status
        or next_verification != current.verification_status
        or review_reasons != current.review_reasons
    )
    state_changed = business_state_changed or bool(system_refreshed_fields)
    if not state_changed:
        return current, {
            "changed_fields": [],
            "model_changed_fields": sorted(model_changed_fields),
            "conflict_fields": [],
            "legacy_unknown_fields": [],
            "system_refreshed_fields": [],
            "review_required": False,
        }

    payload = current.model_dump(mode="json")
    _apply_business_values(payload, final_values)
    for field in _SYSTEM_REFRESH_FIELDS:
        payload[field] = _json_clone(incoming_data.get(field))
    revisions = list(current.revision_history)
    if business_state_changed:
        revisions = [
            *revisions,
            event_revision_snapshot(current, identity_input_included=True),
        ][-20:]
    payload.update(
        {
            "id": current.id,
            "user_id": current.user_id,
            "memory_type": current.memory_type.value,
            "origin": current.origin.value,
            "source": current.source.value,
            "raw_ref": current.raw_ref,
            "created_at": current.created_at.isoformat(),
            "updated_at": now.isoformat(),
            "status": next_status.value,
            "verification_status": next_verification.value,
            "review_reasons": review_reasons,
            "revision_history": [item.model_dump(mode="json") for item in revisions],
        }
    )
    merged = prepare_identity_event(
        EventMemory.model_validate(payload),
        payload.get("person_mentions_payload"),
    )
    return merged, {
        "changed_fields": sorted(changed_fields),
        "model_changed_fields": sorted(model_changed_fields),
        "conflict_fields": sorted(conflict_fields),
        "legacy_unknown_fields": sorted(legacy_unknown_fields),
        "system_refreshed_fields": sorted(system_refreshed_fields),
        "review_required": needs_review,
    }


def _reconcile_mentions(
    previous_mentions: tuple[PersonMention, ...],
    event: EventMemory,
    *,
    now: datetime,
) -> tuple[PersonMention, ...]:
    raw_mentions = list(event.person_mentions_payload or [])
    generated = mentions_from_event_payload(
        user_id=event.user_id,
        event=event,
        raw_mentions=raw_mentions,
        source="source_reextract",
    )
    raw_counts: dict[str, int] = {}
    for raw in raw_mentions:
        if not isinstance(raw, dict):
            continue
        normalized = _normalize_text(
            raw.get("mention_text") or raw.get("name") or raw.get("text")
        )
        if normalized:
            raw_counts[normalized] = raw_counts.get(normalized, 0) + 1
    old_by_name: dict[str, list[PersonMention]] = {}
    for mention in previous_mentions:
        if mention.resolution_status not in _EXPLICIT_MENTION_STATES:
            continue
        old_by_name.setdefault(_normalize_text(mention.normalized_text), []).append(
            mention
        )

    output: list[PersonMention] = []
    for mention in generated:
        normalized = _normalize_text(mention.normalized_text)
        candidates = old_by_name.get(normalized, [])
        if (
            normalized
            and raw_counts.get(normalized) == 1
            and len(candidates) == 1
            and _mentions_compatible(candidates[0], mention)
        ):
            old = candidates[0]
            output.append(
                mention.model_copy(
                    update={
                        "id": old.id,
                        "resolution_status": old.resolution_status,
                        "resolved_person_id": old.resolved_person_id,
                        "suppression_reason": old.suppression_reason,
                        "source": "source_reextract_inherited",
                        "identity_event_version": event.identity_event_version,
                        "created_at": old.created_at,
                        "updated_at": now,
                    }
                )
            )
        else:
            output.append(
                mention.model_copy(
                    update={
                        "identity_event_version": event.identity_event_version,
                        "updated_at": now,
                    }
                )
            )
    return tuple(output)


def _mentions_compatible(old: PersonMention, incoming: PersonMention) -> bool:
    concrete_types = {
        PersonMentionType.SPECIFIC_PERSON,
        PersonMentionType.ROLE,
    }
    if old.mention_type not in concrete_types or incoming.mention_type not in concrete_types:
        return False
    if old.role_domain and incoming.role_domain and old.role_domain != incoming.role_domain:
        return False
    if (
        old.relationship_hint
        and incoming.relationship_hint
        and old.relationship_hint != incoming.relationship_hint
    ):
        return False
    context_score = max(
        _text_similarity(
            old.context_signature or "", incoming.context_signature or ""
        ),
        _text_similarity(old.evidence_text or "", incoming.evidence_text or ""),
    )
    return context_score >= 0.55


def _snapshot_from_event(event: EventMemory) -> _Snapshot:
    return _snapshot_from_payload(event_model_snapshot(event), event)


def _snapshot_from_payload(payload: dict[str, Any], fallback: EventMemory) -> _Snapshot:
    if not isinstance(payload, dict) or not payload:
        return _Snapshot(
            values=_snapshot_from_event_values(fallback),
            known_fields=frozenset(),
        )
    if payload.get("snapshot_contract") == EVENT_MODEL_SNAPSHOT_VERSION:
        values = _values_from_canonical(payload, fallback)
        return _Snapshot(values=values, known_fields=frozenset(_MERGE_FIELDS))
    if (
        payload.get("snapshot_contract") in _LEGACY_EVENT_MODEL_SNAPSHOT_VERSIONS
        or "date" in payload
    ):
        values = _values_from_canonical(payload, fallback)
        return _Snapshot(
            values=values,
            known_fields=frozenset(
                field
                for field in _MERGE_FIELDS
                if field
                not in {"experience_mode", "event_evidence_texts", "quoted_material"}
            ),
        )
    if (
        payload.get("memory_type") == "event"
        or "verification_status" in payload
        or "snapshot_version" in payload
    ):
        values = _values_from_legacy_event_payload(payload, fallback)
        known_fields = set(_MERGE_FIELDS)
        for field in ("experience_mode", "event_evidence_texts", "quoted_material"):
            if field not in payload:
                known_fields.discard(field)
        return _Snapshot(values=values, known_fields=frozenset(known_fields))
    return _values_from_raw_extraction(payload, fallback)


def _snapshot_from_event_values(event: EventMemory) -> dict[str, Any]:
    return _values_from_canonical(event_model_snapshot(event), event)


def _values_from_canonical(
    payload: dict[str, Any],
    fallback: EventMemory,
) -> dict[str, Any]:
    fact = payload.get("fact") if isinstance(payload.get("fact"), dict) else {}
    date = payload.get("date") if isinstance(payload.get("date"), dict) else {}
    values = _fallback_values(fallback)
    values.update(
        {
            "title": payload.get("title"),
            "summary": payload.get("summary", ""),
            "date": {
                "occurred_at": date.get("occurred_at"),
                "occurred_at_raw": date.get("occurred_at_raw"),
                "occurred_at_status": date.get("occurred_at_status", "missing"),
                "occurred_at_reason": date.get("occurred_at_reason"),
            },
            "fact.who": list(fact.get("who") or []),
            "fact.what": fact.get("what", ""),
            "fact.result": fact.get("result"),
            "fact.context": fact.get("context"),
            "fact.trigger": fact.get("trigger"),
        }
    )
    values["emotion_chains"] = _emotion_chains_payload(payload)
    for field in _MERGE_FIELDS:
        if (
            field in {"title", "summary", "date", "emotion_chains"}
            or field.startswith("fact.")
        ):
            continue
        values[field] = _json_clone(payload.get(field))
    return values


def _emotion_chains_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Canonicalize v1/v2 singular snapshots into the v3 plural shape."""

    if "emotion_chains" in payload:
        raw = payload.get("emotion_chains")
    else:
        legacy = payload.get("emotion_chain")
        raw = [] if legacy is None else [legacy]
    if not isinstance(raw, list):
        return []
    result: list[dict[str, Any]] = []
    seen: set[tuple[str | None, ...]] = set()
    fields = ("trigger", "thought", "emotion", "behavior", "outcome")
    for item in raw:
        if not isinstance(item, dict):
            continue
        chain = EmotionChain.model_validate(item)
        data = {
            key: (value.strip() or None) if isinstance(value, str) else None
            for key in fields
            if (value := getattr(chain, key)) is not None
        }
        normalized = EmotionChain(**data)
        signature = tuple(getattr(normalized, key) for key in fields)
        if not any(signature) or signature in seen:
            continue
        seen.add(signature)
        result.append(normalized.model_dump(mode="json"))
    return result


def _values_from_legacy_event_payload(
    payload: dict[str, Any],
    fallback: EventMemory,
) -> dict[str, Any]:
    legacy_payload = dict(payload)
    if "emotion_chains" not in legacy_payload and "emotion_chain" in legacy_payload:
        legacy_payload["emotion_chains"] = _emotion_chains_payload(legacy_payload)
    canonical = event_model_snapshot(
        EventMemory.model_validate(
            {
                **fallback.model_dump(mode="json"),
                **legacy_payload,
                "id": fallback.id,
                "user_id": fallback.user_id,
                "memory_type": "event",
            }
        )
    )
    return _values_from_canonical(canonical, fallback)


def _values_from_raw_extraction(
    payload: dict[str, Any],
    fallback: EventMemory,
) -> _Snapshot:
    values = _fallback_values(fallback)
    known: set[str] = set()
    fact = payload.get("fact") if isinstance(payload.get("fact"), dict) else {}
    direct_fields = (
        "title",
        "summary",
        "emotion_basic",
        "emotion_actual",
        "emotion_intensity",
        "experience_mode",
        "event_evidence_texts",
        "quoted_material",
        "body_sense",
        "thoughts",
        "behavior",
        "emotion_chains",
        "schema_applicability",
        "schema_signals",
        "schema_candidate_evaluations",
        "schema_evaluation_anomalies",
        "schema_mode_signals",
    )
    for field in direct_fields:
        if field in payload:
            values[field] = (
                _emotion_chains_payload(payload)
                if field == "emotion_chains"
                else _json_clone(payload.get(field))
            )
            known.add(field)
    if "emotion_chains" not in payload and "emotion_chain" in payload:
        values["emotion_chains"] = _emotion_chains_payload(payload)
        known.add("emotion_chains")
    for key in ("who", "what", "result", "context", "trigger"):
        field = f"fact.{key}"
        if key in fact:
            values[field] = _json_clone(fact.get(key))
            known.add(field)
    if "occurred_at" in payload or "occurred_at_raw" in payload:
        values["date"] = {
            "occurred_at": payload.get("occurred_at"),
            "occurred_at_raw": payload.get("occurred_at_raw")
            or payload.get("occurred_at"),
            "occurred_at_status": payload.get("occurred_at_status", "valid"),
            "occurred_at_reason": payload.get("occurred_at_reason"),
        }
        known.add("date")
    if "importance_candidate" in payload:
        values["importance"] = payload.get("importance_candidate") or "normal"
        known.add("importance")
    elif "importance" in payload:
        values["importance"] = payload.get("importance")
        known.add("importance")
    if "sensitivity_candidate" in payload and payload.get("sensitivity_candidate"):
        values["sensitivity"] = payload.get("sensitivity_candidate")
        known.add("sensitivity")
    elif "sensitivity" in payload:
        values["sensitivity"] = payload.get("sensitivity")
        known.add("sensitivity")
    if "extraction_confidence" in payload or "confidence" in payload:
        values["confidence"] = payload.get(
            "extraction_confidence", payload.get("confidence")
        )
        known.add("confidence")
    if "person_mentions" in payload:
        values["person_mentions_payload"] = _json_clone(
            payload.get("person_mentions") or []
        )
        known.add("person_mentions_payload")
    values["meaning"] = None
    values["pattern_tags"] = []
    known.update({"meaning", "pattern_tags"})
    return _Snapshot(values=values, known_fields=frozenset(known))


def _fallback_values(event: EventMemory) -> dict[str, Any]:
    data = event.model_dump(mode="json")
    fact = data.get("fact") or {}
    return {
        "title": data.get("title"),
        "summary": data.get("summary", ""),
        "date": {
            "occurred_at": data.get("occurred_at"),
            "occurred_at_raw": data.get("occurred_at_raw"),
            "occurred_at_status": data.get("occurred_at_status"),
            "occurred_at_reason": data.get("occurred_at_reason"),
        },
        "fact.who": list(fact.get("who") or []),
        "fact.what": fact.get("what", ""),
        "fact.result": fact.get("result"),
        "fact.context": fact.get("context"),
        "fact.trigger": fact.get("trigger"),
        "emotion_basic": list(data.get("emotion_basic") or []),
        "emotion_actual": list(data.get("emotion_actual") or []),
        "emotion_intensity": data.get("emotion_intensity"),
        "experience_mode": data.get("experience_mode"),
        "event_evidence_texts": list(data.get("event_evidence_texts") or []),
        "quoted_material": list(data.get("quoted_material") or []),
        "body_sense": data.get("body_sense"),
        "thoughts": data.get("thoughts"),
        "behavior": data.get("behavior"),
        "meaning": data.get("meaning"),
        "emotion_chains": list(data.get("emotion_chains") or []),
        "schema_applicability": dict(data.get("schema_applicability") or {}),
        "schema_signals": list(data.get("schema_signals") or []),
        "schema_candidate_evaluations": list(
            data.get("schema_candidate_evaluations") or []
        ),
        "schema_evaluation_anomalies": list(
            data.get("schema_evaluation_anomalies") or []
        ),
        "schema_mode_signals": list(data.get("schema_mode_signals") or []),
        "pattern_tags": list(data.get("pattern_tags") or []),
        "importance": data.get("importance"),
        "sensitivity": data.get("sensitivity"),
        "confidence": data.get("confidence"),
        "person_mentions_payload": list(data.get("person_mentions_payload") or []),
    }


def _apply_business_values(payload: dict[str, Any], values: dict[str, Any]) -> None:
    payload["title"] = values["title"]
    payload["summary"] = values["summary"]
    date = dict(values["date"] or {})
    for key in (
        "occurred_at",
        "occurred_at_raw",
        "occurred_at_status",
        "occurred_at_reason",
    ):
        payload[key] = date.get(key)
    fact = dict(payload.get("fact") or {})
    for key in ("who", "what", "result", "context", "trigger"):
        fact[key] = _json_clone(values[f"fact.{key}"])
    payload["fact"] = fact
    for field in _MERGE_FIELDS:
        if field in {"title", "summary", "date"} or field.startswith("fact."):
            continue
        payload[field] = _json_clone(values[field])


def _matching_view(snapshot: dict[str, Any], fallback: EventMemory) -> dict[str, Any]:
    normalized = _snapshot_from_payload(snapshot, fallback).values
    date = normalized["date"] or {}
    date_values = {
        _normalize_date(value)
        for value in (date.get("occurred_at"), date.get("occurred_at_raw"))
        if _normalize_date(value)
    }
    mentions = {
        _normalize_text(value)
        for value in (normalized["fact.who"] or [])
        if _normalize_text(value)
    }
    for raw in normalized["person_mentions_payload"] or []:
        if not isinstance(raw, dict):
            continue
        value = _normalize_text(
            raw.get("mention_text") or raw.get("name") or raw.get("text")
        )
        if value:
            mentions.add(value)
    labels = {
        normalized_value
        for value in [
            *(normalized["emotion_basic"] or []),
            *(normalized["emotion_actual"] or []),
            *(normalized["pattern_tags"] or []),
            (normalized["schema_applicability"] or {}).get("category"),
        ]
        if (normalized_value := _normalize_text(value))
        and normalized_value
        not in {"normal", "insufficientevidence", "unreviewed"}
    }
    return {
        "dates": date_values,
        "core_text": " ".join(
            str(value or "")
            for value in (
                normalized["title"],
                normalized["summary"],
                normalized["fact.what"],
            )
        ),
        "context_text": " ".join(
            str(value or "")
            for value in (
                normalized["fact.context"],
                normalized["fact.result"],
                normalized["fact.trigger"],
            )
        ),
        "mentions": mentions,
        "labels": labels,
    }


def _text_similarity(left: str, right: str) -> float:
    left_text = _normalize_text(left)
    right_text = _normalize_text(right)
    if not left_text or not right_text:
        return 0.0
    if left_text == right_text:
        return 1.0
    overlap = _set_similarity(_text_units(left_text), _text_units(right_text))
    sequence = SequenceMatcher(None, left_text, right_text, autojunk=False).ratio()
    return max(overlap, sequence)


def _text_units(value: str) -> set[str]:
    words = set(re.findall(r"[a-z0-9]+", value))
    cjk = "".join(re.findall(r"[\u4e00-\u9fff]", value))
    if len(cjk) == 1:
        words.add(cjk)
    else:
        words.update(cjk[index : index + 2] for index in range(len(cjk) - 1))
    return words


def _set_similarity(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left.intersection(right)) / len(left.union(right))


def _normalize_text(value: Any) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", str(value or "").lower())


def _normalize_date(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    match = re.search(r"\d{4}-\d{2}-\d{2}", text)
    return match.group(0) if match else _normalize_text(text)


def _is_later(left: datetime | None, right: datetime | None) -> bool:
    if left is None or right is None:
        return False
    return _as_utc(left) > _as_utc(right)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _json_clone(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def _event_payload(payload: dict[str, Any]) -> dict[str, Any]:
    event = payload.get("event") if isinstance(payload, dict) else None
    return event if isinstance(event, dict) else payload


def _match_policy_evidence() -> dict[str, Any]:
    return {
        "policy_version": MATCH_POLICY_VERSION,
        "match_threshold": _MATCH_THRESHOLD,
        "plausible_threshold": _PLAUSIBLE_THRESHOLD,
        "unique_margin": _UNIQUE_MARGIN,
        "minimum_signal_count": 2,
        "requires_structural_signal": True,
    }
