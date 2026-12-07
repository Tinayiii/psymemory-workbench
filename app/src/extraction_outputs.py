"""Materialize all event-associated outputs after stable event IDs are known."""

from .basic_facts import basic_facts_from_extraction
from .enums import EdgeStatus, EdgeType, InsightPayloadKind
from .extraction_helpers import answer_memories_from_extracted_item, event_candidate_insights
from .models import DialogueInsight, Edge
from .resource_candidates import resource_event_version
from .source_extraction_versions import source_input_fingerprint


def associated_outputs(source, events, payloads, extraction):
    memories = basic_facts_from_extraction(extraction, [source])
    edges = []
    source_text = source.summary or source.fact.what or ''
    for event, payload in zip(events, payloads, strict=True):
        answers = answer_memories_from_extracted_item(
            user_id=source.user_id, event=event, item=payload, source_text=source_text)
        memories.extend(answers)
        for answer in answers:
            edges.append(Edge(user_id=source.user_id, source_id=answer.id, target_id=event.id,
                edge_type=EdgeType.ANSWER_EVIDENCE, status=EdgeStatus.CONFIRMED,
                properties={'source': 'event_answer_extraction', 'evidence_text': answer.evidence_text}))
        for raw in event_candidate_insights(payload, source_text=source_text):
            metadata = {'original_payload_kind': raw['original_payload_kind'], **raw.get('metadata', {})}
            if raw['payload_kind'] == InsightPayloadKind.RESOURCE:
                metadata.update(source_event_id=event.id, resource_event_version=resource_event_version(event))
            insight = DialogueInsight(user_id=source.user_id, payload_kind=raw['payload_kind'],
                content=raw['content'], source_event_ids=[event.id], sensitivity=event.sensitivity,
                metadata=metadata)
            memories.append(insight)
            edges.append(Edge(user_id=source.user_id, source_id=insight.id, target_id=event.id,
                edge_type=EdgeType.DERIVED_FROM, status=EdgeStatus.CONFIRMED,
                properties={'source': 'event_pending_insight'}))
    for memory in memories:
        memory.source_archive_versions = {source.id: source_input_fingerprint(source)}
    return memories, edges
