"""Evidence and lifecycle changes scoped to an event."""

from __future__ import annotations

from typing import Any

from .enums import (
    AnswerMemoryStatus,
    AnswerStatus,
    InsightPayloadKind,
    MemoryOrigin,
    DialogueInsightStatus,
    EdgeStatus,
    EdgeType,
    MemoryType,
    PatternStatus,
    PersonMentionResolutionStatus,
    ProfileSection,
    ResourceStatus,
)
from .models import (
    AnswerMemory,
    DialogueInsight,
    EventMemory,
    PatternBeliefMemory,
    ResourceMemory,
    UserDynamicsProfile,
    utc_now,
)


def retire_exclusive_event_extractions(repository: Any, event: EventMemory) -> list[str]:
    """Retire event-local results while preserving independently authored memories."""
    now = utc_now()
    retired_ids = []
    for memory_type in (MemoryType.DIALOGUE_INSIGHT, MemoryType.ANSWER):
        for node in repository.list_memories(event.user_id, memory_type):
            if node.origin == MemoryOrigin.EXPLICIT_USER or node.status in {'retired', 'discarded'}:
                continue
            event_ids = set(node.source_event_ids) | set(getattr(node, 'evidence_event_ids', ()))
            if event_ids != {event.id}:
                continue
            if isinstance(node, DialogueInsight):
                if node.payload_kind == InsightPayloadKind.SCHEMA_MODE_SIGNAL:
                    continue
                changes = {"status": DialogueInsightStatus.RETIRED}
            else:
                if node.source_answer_ids or node.aggregation_key:
                    continue
                changes = {"status": AnswerMemoryStatus.RETIRED, "answer_status": AnswerStatus.RETIRED}
            repository.save_memory(node.model_copy(update={**changes, "updated_at": now}))
            retired_ids.append(node.id)

    for mention in repository.list_person_mentions(event.user_id, event_id=event.id):
        if mention.resolution_status in {
            PersonMentionResolutionStatus.REJECTED, PersonMentionResolutionStatus.RETIRED
        }:
            continue
        repository.save_person_mention(mention.model_copy(update={
            "resolution_status": PersonMentionResolutionStatus.RETIRED,
            "suppression_reason": "event_extraction_withdrawn",
            "updated_at": now,
        }))
        retired_ids.append(mention.id)
    local_edge_types = {EdgeType.USED_RESOURCE, EdgeType.RESOURCE_EFFECTIVE_IN, EdgeType.RESOURCE_INEFFECTIVE_IN}
    for edge in repository.list_edges(event.user_id, include_rejected=True, source_id=event.id):
        if edge.edge_type not in local_edge_types or edge.status == EdgeStatus.RETIRED:
            continue
        repository.save_edge(edge.model_copy(update={
            "status": EdgeStatus.RETIRED,
            "properties": {**edge.properties, "retired_reason": "event_extraction_withdrawn"},
            "updated_at": now,
        }))
        retired_ids.append(edge.id)
    return retired_ids


def collect_event_invalidations(
    repository: Any,
    event: EventMemory,
    *,
    reason: str,
) -> list[dict[str, Any]]:
    """List concrete downstream records that cite one event."""

    user_id = event.user_id
    answers = [
        item.id
        for item in repository.list_memories(user_id, MemoryType.ANSWER)
        if isinstance(item, AnswerMemory)
        and event.id in set(item.source_event_ids) | set(item.evidence_event_ids)
        and item.status != AnswerMemoryStatus.RETIRED
    ]
    patterns = [
        item.id
        for item in repository.list_memories(user_id, MemoryType.PATTERN_BELIEF)
        if isinstance(item, PatternBeliefMemory)
        and event.id in item.evidence_event_ids
        and item.status != PatternStatus.RETIRED
    ]
    insights = [
        item
        for item in repository.list_memories(user_id, MemoryType.DIALOGUE_INSIGHT)
        if isinstance(item, DialogueInsight) and event.id in item.source_event_ids
    ]
    pending_insights = [
        item.id
        for item in insights
        if item.status in {DialogueInsightStatus.PENDING, DialogueInsightStatus.EDITING}
    ]
    promoted_insights = [
        item.id for item in insights if item.status == DialogueInsightStatus.PROMOTED
    ]
    profiles = [
        item.id
        for item in repository.list_memories(
            user_id,
            MemoryType.USER_DYNAMICS_PROFILE,
        )
        if isinstance(item, UserDynamicsProfile)
        and (
            event.id in item.evidence_event_ids
            or any(
                event.id in claim.evidence_event_ids
                for section in ProfileSection
                for claim in getattr(item, section.value)
            )
        )
    ]
    pattern_resources: list[str] = []
    for edge in repository.list_edges(
        user_id,
        include_rejected=True,
        edge_type=EdgeType.PATTERN_RESOURCE,
    ):
        evidence_event_ids = edge.properties.get("evidence_event_ids")
        evidence_items = edge.properties.get("evidence_items")
        cites_event = (
            event.id in evidence_event_ids
            if isinstance(evidence_event_ids, list)
            else False
        )
        if not cites_event and isinstance(evidence_items, list):
            cites_event = any(
                isinstance(item, dict)
                and event.id in (item.get("evidence_event_ids") or [])
                for item in evidence_items
            )
        if cites_event:
            pattern_resources.append(edge.id)
    resources = [
        item.id
        for item in repository.list_memories(user_id, MemoryType.RESOURCE)
        if isinstance(item, ResourceMemory)
        and event.id in item.evidence_event_ids
        and item.status != ResourceStatus.RETIRED
    ]
    resource_relations = [
        edge.id
        for edge in repository.list_edges(user_id, include_rejected=True)
        if edge.edge_type
        in {
            EdgeType.USED_RESOURCE,
            EdgeType.RESOURCE_EFFECTIVE_IN,
            EdgeType.RESOURCE_INEFFECTIVE_IN,
        }
        and event.id in {edge.source_id, edge.target_id}
        and edge.status != EdgeStatus.RETIRED
    ]
    mentions = repository.list_person_mentions(user_id, event_id=event.id)
    candidates = [
        item
        for item in repository.list_person_identity_candidates(user_id)
        if event.id in item.source_event_ids
    ]
    participant_edges = repository.list_edges(
        user_id,
        include_rejected=True,
        source_id=event.id,
        edge_type=EdgeType.PARTICIPANT,
    )
    person_projection_ids = _unique_texts(
        [
            *(item.id for item in mentions),
            *(item.id for item in candidates),
            *(item.id for item in participant_edges),
            *(item.target_id for item in participant_edges),
            *(
                item.resolved_person_id
                for item in mentions
                if item.resolved_person_id
            ),
        ]
    )

    invalidations: list[dict[str, Any]] = [
        {"kind": "event", "entity_ids": [event.id], "reason": reason},
    ]
    groups = (
        ("answer_evidence", answers),
        ("pattern_evidence", patterns),
        ("pending_insight", pending_insights),
        ("promoted_insight", promoted_insights),
        ("profile_source", profiles),
        ("pattern_resource", pattern_resources),
        ("resource_evidence", resources),
        ("resource_relation", resource_relations),
        ("person_projection", person_projection_ids),
    )
    invalidations.extend(
        {"kind": kind, "entity_ids": entity_ids}
        for kind, entity_ids in groups
        if entity_ids
    )
    return invalidations


def _unique_texts(values: list[str | None]) -> list[str]:
    return list(dict.fromkeys(str(value) for value in values if value))
