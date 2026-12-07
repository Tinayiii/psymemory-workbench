"""Claim-scoped provenance and append-only audit, shared by profile writes.

An explicit source selection is a provenance assertion, not an inference from
event co-occurrence. Versions are captured only when a claim is reviewed;
changes to its dependencies invalidate those assertions until another review.
"""

from __future__ import annotations

from typing import Any, Callable

from .eligibility import EligibilityPurpose, evaluate
from .enums import EdgeStatus, EdgeType, ProfileSection
from .models import (
    AnswerMemory, Edge, EventMemory, PatternBeliefMemory, PersonMemory,
    ProfileClaim, ResourceMemory, UserDynamicsProfile, utc_now,
)
from .source_archive import is_source_chunk


def confirmed_profile_source(
    node: Any,
    user_id: str,
    get_memory: Callable[[str], Any] | None = None,
    repository: Any | None = None,
) -> bool:
    # The edge contract calls this helper without a repository while it is
    # validating an already materialized target.  Preserve that historical
    # structural check; callers with a resolver use the central evidence gate
    # below and therefore catch stale or missing dependencies.
    if get_memory is None:
        if not isinstance(
            node,
            (AnswerMemory, PersonMemory, PatternBeliefMemory, ResourceMemory),
        ):
            return False
        if node.user_id != user_id or _value(node.status) in {
            "retired",
            "pending",
            "needs_review",
            "merged",
            "ignored",
            "archived",
        }:
            return False
        if _value(node.verification_status) not in {
            "user_confirmed",
            "user_corrected",
        }:
            return False
        return not isinstance(node, PatternBeliefMemory) or (
            bool(node.user_verified) and node.evidence_review_status == "current"
        )
    return evaluate(
        node,
        EligibilityPurpose.PROFILE_SOURCE,
        user_id=user_id,
        get_memory=get_memory,
        repository=repository,
    ).eligible


def validate_profile_sources(
    ids: Any,
    user_id: str,
    get_memory: Callable,
    repository: Any | None = None,
) -> list[str]:
    if not isinstance(ids, list) or any(not isinstance(value, str) or not value.strip() for value in ids):
        raise ValueError("source_memory_ids 必须是已确认长期记忆 ID 数组")
    result = list(dict.fromkeys(value.strip() for value in ids))
    for memory_id in result:
        if not confirmed_profile_source(
            get_memory(memory_id),
            user_id,
            get_memory,
            repository,
        ):
            raise ValueError("画像来源必须是当前用户已确认且有效的回答、人物、模式或资源")
    return result


def profile_claims(profile: UserDynamicsProfile) -> list[ProfileClaim]:
    return [claim for section in ProfileSection for claim in getattr(profile, section.value)]


def _value(value: Any) -> str:
    return str(getattr(value, "value", value))


def _claim_content(claim: ProfileClaim) -> dict:
    return claim.model_dump(mode="json", exclude={
        "updated_at", "created_at", "review_history", "revision", "revision_history",
        "evidence_versions", "evidence_review_status", "source_completeness",
        "review_request_key", "review_request_fingerprint",
    })


def prepare_profile_review(profile: UserDynamicsProfile, previous: Any, get_memory: Callable) -> UserDynamicsProfile:
    old = {claim.id: claim for claim in profile_claims(previous)} if isinstance(previous, UserDynamicsProfile) else {}
    updates = {}
    for section in ProfileSection:
        claims = []
        for claim in getattr(profile, section.value):
            before = old.get(claim.id)
            changed = before is None or _claim_content(claim) != _claim_content(before)
            # A review after invalidation can reaffirm unchanged wording and sources.
            reaffirmed = bool(before and before.evidence_review_status == "needs_review"
                              and claim.evidence_review_status == "current")
            if changed or reaffirmed:
                if before and claim.revision != before.revision:
                    raise ValueError("画像审核冲突：条目版本已变化，请刷新后重试")
                if _value(claim.status) != "retired":
                    validate_profile_sources(claim.source_memory_ids, profile.user_id, get_memory)
                revision = before.revision + 1 if before else 1
                action = ("retire" if _value(claim.status) == "retired" else
                          "reopen" if before and _value(before.status) == "retired" else
                          "undo" if before and len(claim.revision_history) < len(before.revision_history) else
                          "correct" if before else "confirm")
                source_events = list(claim.evidence_event_ids)
                for memory_id in claim.source_memory_ids:
                    source = get_memory(memory_id)
                    for event_id in [*getattr(source, "evidence_event_ids", []), *getattr(source, "source_event_ids", [])]:
                        event = get_memory(event_id)
                        if isinstance(event, EventMemory) and event.user_id == profile.user_id and event_id not in source_events:
                            source_events.append(event_id)
                claim = claim.model_copy(update={"evidence_event_ids": source_events})
                versions = {
                    memory_id: node.updated_at.isoformat()
                    for memory_id in [*claim.source_memory_ids, *claim.evidence_event_ids]
                    if (node := get_memory(memory_id)) is not None and node.user_id == profile.user_id
                }
                audit = {
                    "id": f"profile-review:{claim.id}:{revision}", "claim_id": claim.id,
                    "claim_revision": revision, "action": action, "status": _value(claim.status),
                    "reviewed_by": "user", "created_at": utc_now().isoformat(),
                    "snapshot": _claim_content(claim), "evidence_versions": versions,
                    "idempotency_key": claim.review_request_key,
                    "payload_fingerprint": claim.review_request_fingerprint,
                }
                claim = claim.model_copy(update={
                    "revision": revision, "review_history": [*(before.review_history if before else []), audit],
                    "evidence_versions": versions,
                })
            elif before:
                # Caller snapshots must not truncate durable audit on undo/retry.
                claim = claim.model_copy(update={"revision": before.revision,
                    "review_history": before.review_history, "evidence_versions": before.evidence_versions})
            claims.append(refresh_claim_sources(claim, profile.user_id, get_memory))
        updates[section.value] = claims
    return profile.model_copy(update=updates)


def _event_current(node: Any, user_id: str) -> bool:
    return isinstance(node, EventMemory) and node.user_id == user_id and not is_source_chunk(node) and _value(node.status) in {"active", "revised"}


def refresh_claim_sources(claim: ProfileClaim, user_id: str, get_memory: Callable) -> ProfileClaim:
    current_l2 = [memory_id for memory_id in claim.source_memory_ids
                  if confirmed_profile_source(get_memory(memory_id), user_id, get_memory)
                  and claim.evidence_versions.get(memory_id) == get_memory(memory_id).updated_at.isoformat()]
    invalid = len(current_l2) != len(claim.source_memory_ids)
    for memory_id in claim.evidence_event_ids:
        node = get_memory(memory_id)
        if not _event_current(node, user_id) or claim.evidence_versions.get(memory_id) != node.updated_at.isoformat():
            invalid = True
    return claim.model_copy(update={
        "source_completeness": "complete" if current_l2 and not invalid else "incomplete",
        "evidence_review_status": "needs_review" if invalid else "current",
    })


def refresh_profile_sources(profile: UserDynamicsProfile, get_memory: Callable) -> UserDynamicsProfile:
    return profile.model_copy(update={section.value: [refresh_claim_sources(claim, profile.user_id, get_memory)
        for claim in getattr(profile, section.value)] for section in ProfileSection})


def profile_source_edges(profile: UserDynamicsProfile, existing: list[Edge], get_memory: Callable) -> list[Edge]:
    """Recompute each aggregate, preserving every old item and its revisions."""
    old_edges = {(edge.edge_type, edge.target_id): edge for edge in existing
                 if edge.source_id == profile.id and edge.edge_type in {EdgeType.DERIVED_FROM, EdgeType.PROFILE_EVIDENCE}}
    desired: dict[tuple, list[dict]] = {}
    for claim in profile_claims(profile):
        for edge_type, ids in [(EdgeType.DERIVED_FROM, claim.source_memory_ids),
                               (EdgeType.PROFILE_EVIDENCE, claim.evidence_event_ids)]:
            for memory_id in ids:
                node = get_memory(memory_id)
                if node is None or node.user_id != profile.user_id:
                    continue
                valid = (confirmed_profile_source(node, profile.user_id, get_memory) if edge_type == EdgeType.DERIVED_FROM
                         else _event_current(node, profile.user_id))
                status = "retired" if _value(claim.status) == "retired" or _value(node.status) in {"retired", "archived", "discarded", "merged"} else (
                    "active" if valid and claim.evidence_review_status == "current" else "proposed")
                desired.setdefault((edge_type, memory_id), []).append({
                    "evidence_id": f"profile-claim:{claim.id}", "claim_id": claim.id,
                    "claim_revision": claim.revision, "claim_status": _value(claim.status),
                    "status": status, "review_record_id": (claim.review_history[-1]["id"] if claim.review_history else f"legacy-claim:{claim.id}"),
                    "review_history": claim.review_history, "source_version": claim.evidence_versions.get(memory_id, "legacy-unknown"),
                    "event_versions": {event_id: claim.evidence_versions.get(event_id, "legacy-unknown") for event_id in claim.evidence_event_ids},
                })
    result = []
    for key in old_edges.keys() | desired.keys():
        edge_type, memory_id = key
        node = get_memory(memory_id)
        if node is None:
            continue
        old_edge = old_edges.get(key)
        old_items = {str(item.get("claim_id")): {
            "claim_revision": 1, "claim_status": "active",
            "review_record_id": f"legacy-claim:{item['claim_id']}", **item,
        } for item in (old_edge.properties.get("evidence_items", []) if old_edge else []) if isinstance(item, dict) and item.get("claim_id")}
        incoming = {item["claim_id"]: item for item in desired.get(key, [])}
        items = []
        for claim_id in old_items.keys() | incoming.keys():
            before = old_items.get(claim_id)
            item = incoming.get(claim_id) or {**{k: v for k, v in before.items() if k != "revisions"}, "status": "retired"}
            revisions = list(before.get("revisions", [])) if before else []
            if before and {k: v for k, v in before.items() if k != "revisions"} != item:
                snapshot = {k: v for k, v in before.items() if k != "revisions"}
                if not revisions or revisions[-1] != snapshot:
                    revisions.append(snapshot)
            items.append({**item, "revisions": revisions})
        if not items:
            continue
        items.sort(key=lambda item: item["claim_id"])
        status = (EdgeStatus.CONFIRMED if any(item["status"] == "active" for item in items) else
                  EdgeStatus.PROPOSED if any(item["status"] == "proposed" for item in items) else EdgeStatus.RETIRED)
        evidence_event_ids = sorted({
            event_id
            for item in items
            for event_id in item.get("event_versions", {})
            if str(event_id).strip()
        })
        evidence_versions = {
            event_id: item.get("event_versions", {}).get(event_id)
            for item in items
            for event_id in item.get("event_versions", {})
            if item.get("event_versions", {}).get(event_id)
        }
        properties = {**(old_edge.properties if old_edge else {}),
            "source": "profile_claim_review", "profile_claim_ids": [item["claim_id"] for item in items if item["status"] == "active"],
            "claim_revision": max(item["claim_revision"] for item in items),
            # ``relation_status`` describes the aggregate edge; the item-level
            # ``claim_status`` remains the authoritative claim lifecycle value.
            "claim_status": status.value, "claim_statuses": sorted({item["claim_status"] for item in items}),
            "relation_status": status.value,
            "review_record_id": items[-1]["review_record_id"],
            "source_version": node.updated_at.isoformat(), "event_version": node.updated_at.isoformat(),
            "evidence_event_ids": evidence_event_ids,
            "evidence_versions": evidence_versions,
            "evidence_items": items, "evidence_review_status": "needs_review" if status == EdgeStatus.PROPOSED else "current",
        }
        edge = old_edge or Edge(user_id=profile.user_id, source_id=profile.id, target_id=memory_id, edge_type=edge_type)
        if old_edge and old_edge.status == status and old_edge.properties == properties:
            continue
        result.append(edge.model_copy(update={"status": status, "properties": properties, "updated_at": utc_now()}))
    return result
