"""Project event-local resource signals into a small, auditable review queue.

Version 2 is opt-in at extraction; historical candidates keep their old contract.
The projection never writes a resource or silently confirms an effect.
"""
from __future__ import annotations

import hashlib
import json
import unicodedata
from collections import defaultdict

from .enums import DialogueInsightStatus, EventStatus, MemoryType, VerificationStatus
from .models import DialogueInsight, EventMemory

PENDING = {DialogueInsightStatus.PENDING, DialogueInsightStatus.EDITING}


def resource_event_version(event):
    """Freeze evidence-bearing content, independently of review timestamps."""
    snapshot = event.model_dump(mode="json", include={
        "summary", "fact", "occurred_at", "occurred_at_raw", "thoughts",
        "behavior", "meaning", "emotion_basic", "emotion_actual", "body_sense",
    })
    return hashlib.sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def managed_candidate(item):
    return isinstance(item, DialogueInsight) and item.metadata.get("resource_policy_version") == 2


def _text(value):
    return "".join(unicodedata.normalize("NFKC", str(value or "")).split()).casefold()


def _key(item):
    meta = _signal(item)
    return (_text(meta.get("name")), meta.get("resource_type"))


def _signal(item):
    return item.metadata.get("resource_original_signal") or item.metadata


def _event_key(event):
    # Equal dated facts are conservatively deduplicated across reimports.
    return (_text(event.fact.what or event.summary), str(event.occurred_at or event.occurred_at_raw or ""))


def _strong(item):
    meta = _signal(item)
    return bool((meta.get("effect_decision") == "effective" and meta.get("effect_evidence_text"))
                or meta.get("reliance_evidence_text"))


def project_resource_queue(repository, user_id, *, nodes=None):
    """Return pending non-resource/legacy items plus eligible resource groups."""
    if nodes is None:
        nodes = repository.list_memories(user_id)
    events = {item.id: item for item in nodes if isinstance(item, EventMemory)}
    insights = [item for item in nodes if isinstance(item, DialogueInsight)]
    result = [item for item in insights if item.status in PENDING and not managed_candidate(item)]
    groups = defaultdict(list)
    for item in insights:
        if managed_candidate(item):
            groups[_key(item)].append(item)
    for items in groups.values():
        rejected = [item for item in items if item.verification_status == VerificationStatus.REJECTED]
        last_rejection = max((item.updated_at for item in rejected), default=None)
        reviewed_keys = {
            _event_key(events[eid])
            for item in items if item.status in {DialogueInsightStatus.PROMOTED, DialogueInsightStatus.ACCEPTED}
            or item.verification_status == VerificationStatus.REJECTED
            for eid in item.source_event_ids if eid in events
        }
        eligible = []
        for item in items:
            eid = _signal(item).get("source_event_id")
            event = events.get(eid)
            if item.status not in PENDING or not event or event.status not in {EventStatus.ACTIVE, EventStatus.REVISED}:
                continue
            if _signal(item).get("resource_event_version") != resource_event_version(event):
                continue
            if _event_key(event) in reviewed_keys:
                continue
            if not (_signal(item).get("support_evidence_text") or _strong(item)):
                continue
            if last_rejection and (item.created_at <= last_rejection or not _strong(item)):
                continue
            eligible.append((item, event))
        if not eligible:
            continue
        eligible.sort(key=lambda pair: (pair[0].created_at, pair[0].id))
        unique = {}
        reference_keys = {}
        for item, event in eligible:
            identity = _event_key(event)
            if event.raw_ref:
                identity = reference_keys.setdefault(event.raw_ref, identity)
            previous = unique.get(identity)
            if previous is None or _strong(item):
                unique[identity] = (item, event)
        evidence = list(unique.values())
        helpful = [item for item, _ in evidence if _signal(item).get("effect_decision") == "effective" and _signal(item).get("effect_evidence_text")]
        unknown_count = sum(not _signal(item).get("effect_decision") for item, _ in evidence)
        if not helpful and unknown_count < 2 and not (last_rejection and any(_strong(item) for item, _ in evidence)):
            continue
        representative = evidence[0][0]
        rows = [{
            "insight_id": item.id,
            "event_id": event.id,
            "event_version": event.updated_at.isoformat(),
            "evidence_text": _signal(item).get("evidence_text", ""),
            "effect_decision": _signal(item).get("effect_decision"),
        } for item, event in evidence]
        token_input = [(item.id, item.updated_at.isoformat(), event.updated_at.isoformat()) for item, event in eligible]
        token = hashlib.sha256(json.dumps(token_input, sort_keys=True).encode()).hexdigest()
        result.append(representative.model_copy(update={
            "source_event_ids": list(dict.fromkeys(row["event_id"] for row in rows)),
            "metadata": {**representative.metadata,
                "resource_original_signal": dict(_signal(representative)),
                "resource_group_token": token,
                "resource_group_members": [item.id for item, _ in eligible],
                "resource_evidence": rows,
                "usage_event_count": len(rows),
                "helpful_event_count": len(helpful),
                "reconsideration_reason": "出现了新的明确帮助、信任或再次依靠的证据" if last_rejection else None,
            },
        }))
    return result
